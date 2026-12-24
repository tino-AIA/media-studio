package com.example.mediastudio.data.api

import android.content.Context
import android.net.Uri
import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.database.StandaloneDatabaseProvider
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.datasource.cache.CacheDataSink
import androidx.media3.datasource.cache.CacheDataSource
import androidx.media3.datasource.cache.CacheWriter
import androidx.media3.datasource.cache.LeastRecentlyUsedCacheEvictor
import androidx.media3.datasource.cache.SimpleCache
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.ConcurrentHashMap

@OptIn(UnstableApi::class)
object StreamPrewarmManager {
    private const val STREAM_UA =
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    private const val HEADER_PREFETCH_BYTES = 1536L * 1024L // Prvih 1.5 MB (moov / Cues keyframe indeks bez zagušenja Archive.org-a)
    private const val HEADER_CACHE_MAX_BYTES = 45L * 1024L * 1024L // Namjenski 45 MB cache samo za zaglavlja/indekse

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val resolvedCdnCache = ConcurrentHashMap<String, Pair<String, Long>>()
    private val prewarmedUrls = ConcurrentHashMap.newKeySet<String>()

    @Volatile
    private var activePrewarmJob: Job? = null

    @Volatile
    private var headerCacheInstance: SimpleCache? = null

    fun getHeaderCache(context: Context): SimpleCache {
        return headerCacheInstance ?: synchronized(this) {
            headerCacheInstance ?: run {
                val appCtx = context.applicationContext
                val cacheDir = File(appCtx.cacheDir, "exo_header_index_cache_v1")
                val evictor = LeastRecentlyUsedCacheEvictor(HEADER_CACHE_MAX_BYTES)
                val dbProvider = StandaloneDatabaseProvider(appCtx)
                SimpleCache(cacheDir, evictor, dbProvider).also { headerCacheInstance = it }
            }
        }
    }

    fun invalidateCachedUrl(rawUrl: String) {
        val trimmed = rawUrl.trim()
        val httpsUrl = if (trimmed.startsWith("http://archive.org/")) {
            "https://" + trimmed.removePrefix("http://")
        } else {
            trimmed
        }
        resolvedCdnCache.remove(trimmed)
        resolvedCdnCache.remove(httpsUrl)
        prewarmedUrls.remove(trimmed)
        prewarmedUrls.remove(httpsUrl)
    }

    fun buildHttpDataSourceFactory(): DefaultHttpDataSource.Factory {
        return DefaultHttpDataSource.Factory()
            .setUserAgent(STREAM_UA)
            .setAllowCrossProtocolRedirects(true)
            .setConnectTimeoutMs(15_000)
            .setReadTimeoutMs(35_000)
            .setDefaultRequestProperties(
                mapOf(
                    "Accept-Encoding" to "identity",
                    "Connection" to "keep-alive"
                )
            )
    }

    /**
     * Gradi CacheDataSource koji cita iz 45 MB zaglavlje-cachea i zapisuje samo prvih 3 MB
     * (kako bi Firestick flash ostao potpuno rasterecen kod velikih 4K/1080p filmova).
     */
    fun buildHeaderOnlyCacheDataSourceFactory(context: Context): CacheDataSource.Factory {
        val cache = getHeaderCache(context)
        val upstream = buildHttpDataSourceFactory()
        val limitedSinkFactory = CacheDataSink.Factory()
            .setCache(cache)
            .setFragmentSize(1024L * 1024L)
        return CacheDataSource.Factory()
            .setCache(cache)
            .setUpstreamDataSourceFactory(upstream)
            .setCacheWriteDataSinkFactory(limitedSinkFactory)
            .setFlags(CacheDataSource.FLAG_IGNORE_CACHE_ON_ERROR)
    }

    /**
     * Read-only CacheDataSource za samu reprodukciju: čita predgrijana zaglavlja (moov/Cues)
     * iz cachea, ali NE piše cijeli film na sporu eMMC memoriju Fire TV Sticka.
     */
    fun buildPlaybackCacheDataSourceFactory(context: Context): CacheDataSource.Factory {
        val cache = getHeaderCache(context)
        val upstream = buildHttpDataSourceFactory()
        return CacheDataSource.Factory()
            .setCache(cache)
            .setUpstreamDataSourceFactory(upstream)
            .setCacheWriteDataSinkFactory(null)
            .setFlags(CacheDataSource.FLAG_IGNORE_CACHE_ON_ERROR)
    }

    suspend fun resolveDirectCdnUrlAndSize(rawUrl: String): Pair<String, Long> = withContext(Dispatchers.IO) {
        val httpsUrl = if (rawUrl.startsWith("http://archive.org/")) {
            "https://" + rawUrl.removePrefix("http://")
        } else {
            rawUrl
        }
        resolvedCdnCache[httpsUrl]?.let { return@withContext it }
        if (!httpsUrl.contains("archive.org/download/")) return@withContext (httpsUrl to 0L)

        var current = httpsUrl
        var contentLen = 0L
        try {
            repeat(4) {
                val conn = URL(current).openConnection() as HttpURLConnection
                conn.instanceFollowRedirects = false
                conn.requestMethod = "HEAD"
                conn.setRequestProperty("User-Agent", STREAM_UA)
                conn.connectTimeout = 4000
                conn.readTimeout = 4000
                val code = conn.responseCode
                val loc = conn.getHeaderField("Location")
                val cl = conn.getHeaderField("Content-Length")?.toLongOrNull() ?: 0L
                if (cl > 0L) contentLen = cl
                conn.disconnect()
                if (code in 300..399 && !loc.isNullOrBlank()) {
                    current = if (loc.startsWith("http")) loc else URL(URL(current), loc).toString()
                } else {
                    val result = current to contentLen
                    resolvedCdnCache[httpsUrl] = result
                    return@withContext result
                }
            }
        } catch (_: Exception) {
        }
        val result = current to contentLen
        if (current != httpsUrl || contentLen > 0L) {
            resolvedCdnCache[httpsUrl] = result
        }
        result
    }

    /**
     * Tihi prefetch na DetailsScreen / SeriesScreen: unaprijed otvara TLS konekciju,
     * razrjesava Archive.org CDN redirect i sprema prvih 3 MB (moov / Cues keyframe indeks)
     * prije nego korisnik klikne Gledaj.
     */
    fun prewarmStreamHeader(context: Context, rawUrl: String) {
        val trimmed = rawUrl.trim()
        if (!trimmed.startsWith("http")) return
        if (!prewarmedUrls.add(trimmed)) return

        val appCtx = context.applicationContext
        activePrewarmJob?.cancel()
        activePrewarmJob = scope.launch {
            try {
                val (cdnUrl, totalSize) = resolveDirectCdnUrlAndSize(trimmed)
                val bytesToFetch = if (totalSize in 1L until HEADER_PREFETCH_BYTES) {
                    totalSize
                } else {
                    HEADER_PREFETCH_BYTES
                }
                val cacheDs = buildHeaderOnlyCacheDataSourceFactory(appCtx).createDataSource()
                val dataSpec = DataSpec.Builder()
                    .setUri(Uri.parse(cdnUrl))
                    .setPosition(0L)
                    .setLength(bytesToFetch)
                    .build()
                val writer = CacheWriter(cacheDs, dataSpec, ByteArray(64 * 1024), null)
                writer.cache()
            } catch (_: Exception) {
                prewarmedUrls.remove(trimmed)
            }
        }
    }
}
