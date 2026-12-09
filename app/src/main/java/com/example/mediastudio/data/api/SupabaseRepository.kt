package com.example.mediastudio.data.api

import android.content.Context
import android.util.JsonReader
import android.util.JsonToken
import com.example.mediastudio.BuildConfig
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.InputStream
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.util.concurrent.ConcurrentHashMap
import java.util.zip.GZIPInputStream
import java.util.zip.GZIPOutputStream

data class SupabaseEpisodeItem(
    val season: Int = 1,
    val episode: Int = 0,
    val title: String,
    val url: String,
    val duration: String = "",
    val fallbackUrl: String = ""
)

data class SupabaseCatalogItem(
    val id: Long,
    val archiveId: String,
    val tmdbId: Int,
    val title: String,
    val mediaType: String,
    val genres: List<String>,
    val releaseYear: Int,
    val rating: Double,
    val popularityScore: Double,
    val descriptionHr: String,
    val posterUrl: String,
    val backdropUrl: String,
    val streamUrl: String,
    val episodes: List<SupabaseEpisodeItem>,
    val isFeatured: Boolean,
    val isValid: Boolean = true,
    val tmdbRuntime: Int = 0,
    val archiveRuntime: Int = 0,
    val originalLanguage: String = "",
    val productionCountries: List<String> = emptyList()
)

data class SupabaseAuthor(
    val id: Long,
    val name: String,
    val archiveId: String,
    val bioHr: String,
    val photoUrl: String,
    val sortOrder: Int
)

data class SupabaseAuthorMovie(
    val id: Long,
    val authorId: Long,
    val title: String,
    val releaseYear: Int,
    val streamUrl: String,
    val posterUrl: String,
    val descriptionHr: String
)

data class SupabaseFranchise(
    val id: Long,
    val tmdbCollectionId: Long,
    val name: String,
    val descriptionHr: String,
    val posterUrl: String,
    val backdropUrl: String,
    val movieCount: Int,
    val sortOrder: Int
)

data class SupabaseFranchiseMovie(
    val id: Long,
    val franchiseId: Long,
    val tmdbId: Int,
    val title: String,
    val releaseYear: Int,
    val streamUrl: String,
    val posterUrl: String,
    val backdropUrl: String,
    val descriptionHr: String,
    val rating: Double,
    val chronologicalOrder: Int
)

private class ParsedMirrorBundle(
    val catalog: List<SupabaseCatalogItem>,
    val authors: List<SupabaseAuthor>,
    val franchises: List<SupabaseFranchise>,
    val authorMovies: List<SupabaseAuthorMovie>,
    val franchiseMovies: List<SupabaseFranchiseMovie>
)

object SupabaseRepository {
    private const val SUPABASE_REST_URL = "https://hhuntwcmoqburmxzxdhb.supabase.co/rest/v1"
    private const val SUPABASE_PUBLISHABLE_KEY = "sb_publishable_slQrGiZS2J0TdHoksC7cug_7jw3JoQ4"

    private const val CATALOG_ULTRA_LITE_COLUMNS =
        "id,archive_id,tmdb_id,title,media_type,genres,release_year,rating,popularity_score," +
            "poster_url,stream_url,is_featured,is_valid,tmdb_runtime,archive_runtime," +
            "original_language,production_countries"

    private const val MIRROR_GZ_CACHE_FILE = "cloudflare_mirror_cache_v7.json.gz"
    private const val MIRROR_HOME_GZ_CACHE_FILE = "cloudflare_mirror_home_v1.json.gz"
    private const val MIRROR_ETAG_FILE = "cloudflare_mirror_etag_v1.txt"
    private const val CATALOG_CACHE_FILE = "supabase_catalog_ultralite_v5.json"
    private const val AUTHORS_CACHE_FILE = "supabase_authors_cache.json"
    private const val FRANCHISES_CACHE_FILE = "supabase_franchises_cache.json"

    private val JUNK_MEDIA_REGEX = Regex(
        "(?i)(commentary|watch[\\s._-]*along|walkthrough|longplay|gameplay|playthrough|speedrun|" +
            "trailer|teaser|preview|review|reaction|reacts|ps2|ps3|ps4|gamecube|xbox|nintendo|wii|pcsx2|dolphin|emulator)"
    )

    private val SHORT_CARTOON_GENRES = setOf(
        "Disney kratki crtići",
        "Klasični crtići",
        "Ex-Yu crtići"
    )

    private var filesDirRef: File? = null
    private var cacheDirRef: File? = null

    @Volatile
    var lastSyncDiagnostic: String = "Inicijalizacija..."
        private set

    @Volatile
    var onSyncStatusChanged: ((String) -> Unit)? = null

    private fun reportSyncStatus(msg: String) {
        lastSyncDiagnostic = msg
        try {
            onSyncStatusChanged?.invoke(msg)
        } catch (_: Exception) {
        }
    }

    @Volatile
    private var catalogItems: List<SupabaseCatalogItem> = emptyList()

    @Volatile
    private var authors: List<SupabaseAuthor> = emptyList()

    @Volatile
    private var franchises: List<SupabaseFranchise> = emptyList()

    @Volatile
    var isHomeLiteLoadedOnly: Boolean = false
        private set

    @Volatile
    var lastSyncWasNotModified: Boolean = false
        private set

    private val posterByArchiveId = ConcurrentHashMap<String, String>()
    private val posterByTitle = ConcurrentHashMap<String, String>()
    private val itemByArchiveId = ConcurrentHashMap<String, SupabaseCatalogItem>()
    private val itemByStreamUrl = ConcurrentHashMap<String, SupabaseCatalogItem>()

    private val episodesByArchiveId = ConcurrentHashMap<String, List<SupabaseEpisodeItem>>()
    private val descriptionByArchiveId = ConcurrentHashMap<String, String>()
    private val authorMoviesByAuthorId = ConcurrentHashMap<Long, List<SupabaseAuthorMovie>>()
    private val authorMovieByStreamUrl = ConcurrentHashMap<String, SupabaseAuthorMovie>()
    private val franchiseMoviesByFranchiseId = ConcurrentHashMap<Long, List<SupabaseFranchiseMovie>>()
    private val franchiseMovieByStreamUrl = ConcurrentHashMap<String, SupabaseFranchiseMovie>()

    fun init(context: Context) {
        if (filesDirRef == null) {
            val appCtx = context.applicationContext
            val fDir = appCtx.filesDir
            filesDirRef = fDir
            cacheDirRef = appCtx.cacheDir
            listOf(
                "supabase_catalog_cache.json",
                "supabase_catalog_lite_v2.json",
                "supabase_catalog_ultralite_v3.json",
                "supabase_catalog_ultralite_v4.json",
                "supabase_author_movies_cache.json"
            ).forEach { oldName ->
                try { File(fDir, oldName).delete() } catch (_: Exception) { }
            }
            loadFromDiskCache()
        }
    }

    private fun readCacheFile(fileName: String): String? {
        val dir = filesDirRef ?: return null
        val file = File(dir, fileName)
        return try {
            if (file.exists() && file.length() > 2) file.readText(Charsets.UTF_8) else null
        } catch (_: Exception) {
            null
        }
    }

    private fun writeCacheFile(fileName: String, content: String) {
        val dir = filesDirRef ?: return
        try {
            File(dir, fileName).writeText(content, Charsets.UTF_8)
        } catch (_: Exception) {
        }
    }

    private fun openAutoDecompressStream(rawStream: InputStream, forceGzipHint: Boolean = false): InputStream {
        val buffered = BufferedInputStream(rawStream, 64 * 1024)
        buffered.mark(2)
        val b1 = buffered.read()
        val b2 = buffered.read()
        buffered.reset()
        val isGzip = (b1 == 0x1f && b2 == 0x8b) || forceGzipHint
        return if (isGzip) GZIPInputStream(buffered, 64 * 1024) else buffered
    }

    fun hasFullDiskCache(): Boolean {
        val dir = filesDirRef ?: return false
        val f = File(dir, MIRROR_GZ_CACHE_FILE)
        return f.exists() && f.length() > 16L
    }

    fun loadFullDiskCacheInBackground(): Boolean {
        if (!isHomeLiteLoadedOnly && catalogItems.isNotEmpty()) return true
        val dir = filesDirRef ?: return false
        val mirrorGzFile = File(dir, MIRROR_GZ_CACHE_FILE)
        if (!mirrorGzFile.exists() || mirrorGzFile.length() <= 16L) return false
        return try {
            FileInputStream(mirrorGzFile).use { fis ->
                val stream = openAutoDecompressStream(fis, forceGzipHint = false)
                val bundle = parseMirrorStream(stream)
                if (bundle.catalog.isNotEmpty()) {
                    isHomeLiteLoadedOnly = false
                    applyParsedMirrorBundle(bundle)
                    true
                } else {
                    false
                }
            }
        } catch (_: Exception) {
            try { mirrorGzFile.delete() } catch (_: Exception) { }
            try { File(dir, MIRROR_ETAG_FILE).delete() } catch (_: Exception) { }
            false
        }
    }

    private fun loadFromDiskCache() {
        val dir = filesDirRef ?: return
        // 1. Uvijek prvo učitaj lagani Home spremnik (~250 KB) za trenutačno pokretanje (<1s na Fire TV Sticku)
        val homeGzFile = File(dir, MIRROR_HOME_GZ_CACHE_FILE)
        if (homeGzFile.exists() && homeGzFile.length() > 16L) {
            try {
                FileInputStream(homeGzFile).use { fis ->
                    val stream = openAutoDecompressStream(fis, forceGzipHint = false)
                    val bundle = parseMirrorStream(stream)
                    if (bundle.catalog.isNotEmpty()) {
                        isHomeLiteLoadedOnly = true
                        applyParsedMirrorBundle(bundle)
                        return
                    }
                }
            } catch (_: Exception) {
                try { homeGzFile.delete() } catch (_: Exception) { }
            }
        }

        // 2. Ako lagani Home spremnik još ne postoji, učitaj puni R2 spremnik
        val mirrorGzFile = File(dir, MIRROR_GZ_CACHE_FILE)
        if (mirrorGzFile.exists() && mirrorGzFile.length() > 16L) {
            try {
                FileInputStream(mirrorGzFile).use { fis ->
                    val stream = openAutoDecompressStream(fis, forceGzipHint = false)
                    val bundle = parseMirrorStream(stream)
                    if (bundle.catalog.isNotEmpty()) {
                        isHomeLiteLoadedOnly = false
                        applyParsedMirrorBundle(bundle)
                        return
                    }
                }
            } catch (_: Exception) {
                try { mirrorGzFile.delete() } catch (_: Exception) { }
                try { File(dir, MIRROR_ETAG_FILE).delete() } catch (_: Exception) { }
            }
        }

        val legacyCatalogFile = File(dir, CATALOG_CACHE_FILE)
        if (legacyCatalogFile.exists() && legacyCatalogFile.length() > 2L) {
            try {
                FileInputStream(legacyCatalogFile).use { fis ->
                    JsonReader(InputStreamReader(BufferedInputStream(fis, 64 * 1024), Charsets.UTF_8)).use { reader ->
                        reader.isLenient = true
                        updateCatalogMemory(readCatalogArrayStream(reader))
                    }
                }
            } catch (_: Exception) {
            }
        }
        readCacheFile(AUTHORS_CACHE_FILE)?.let { jsonStr ->
            try { authors = parseAuthorsArray(JSONArray(jsonStr)) } catch (_: Exception) { }
        }
        readCacheFile(FRANCHISES_CACHE_FILE)?.let { jsonStr ->
            try { franchises = parseFranchisesArray(JSONArray(jsonStr)) } catch (_: Exception) { }
        }
    }

    private fun applyParsedMirrorBundle(bundle: ParsedMirrorBundle) {
        updateCatalogMemory(bundle.catalog)

        if (bundle.authors.isNotEmpty()) {
            authors = bundle.authors
        }
        if (bundle.franchises.isNotEmpty()) {
            franchises = bundle.franchises
        }
        if (bundle.authorMovies.isNotEmpty()) {
            authorMoviesByAuthorId.clear()
            authorMovieByStreamUrl.clear()
            bundle.authorMovies.groupBy { it.authorId }.forEach { (aId, list) ->
                authorMoviesByAuthorId[aId] = list
            }
            for (m in bundle.authorMovies) {
                if (m.streamUrl.isNotBlank()) authorMovieByStreamUrl[m.streamUrl] = m
                if (m.posterUrl.isNotBlank()) {
                    val lowerTitle = m.title.lowercase().trim()
                    posterByTitle[lowerTitle] = m.posterUrl
                    posterByTitle[lowerTitle.replace(Regex("\\(\\d{4}\\)"), "").trim()] = m.posterUrl
                }
            }
        }
        if (bundle.franchiseMovies.isNotEmpty()) {
            franchiseMoviesByFranchiseId.clear()
            franchiseMovieByStreamUrl.clear()
            bundle.franchiseMovies.groupBy { it.franchiseId }.forEach { (fId, list) ->
                franchiseMoviesByFranchiseId[fId] = list
            }
            for (m in bundle.franchiseMovies) {
                if (m.streamUrl.isNotBlank()) franchiseMovieByStreamUrl[m.streamUrl] = m
                if (m.posterUrl.isNotBlank()) {
                    val lowerTitle = m.title.lowercase().trim()
                    posterByTitle[lowerTitle] = m.posterUrl
                    posterByTitle[lowerTitle.replace(Regex("\\(\\d{4}\\)"), "").trim()] = m.posterUrl
                }
            }
        }
    }


    private fun saveCompactHomeCache(dir: File, fullBundle: ParsedMirrorBundle) {
        val topMovies = fullBundle.catalog.filter { it.mediaType == "movie" }.take(650)
        val topSeries = fullBundle.catalog.filter { it.mediaType == "series" }.take(250)
        val topConcerts = fullBundle.catalog.filter { it.mediaType == "concert" }.take(250)
        val liteItems = (topMovies + topSeries + topConcerts).distinctBy { it.archiveId }
        if (liteItems.isEmpty()) return

        val tmpHome = File(dir, "$MIRROR_HOME_GZ_CACHE_FILE.build")
        FileOutputStream(tmpHome).use { fos ->
            GZIPOutputStream(fos).use { gos ->
                val writer = gos.bufferedWriter(Charsets.UTF_8)
                writer.write("{\"is_home_lite\":true,\"catalog_items\":[")
                liteItems.forEachIndexed { idx, it ->
                    if (idx > 0) writer.write(",")
                    val genresJson = it.genres.joinToString(",") { g -> JSONObject.quote(g) }
                    val countriesJson = it.productionCountries.joinToString(",") { c -> JSONObject.quote(c) }
                    writer.write(
                        "{\"id\":${it.id}," +
                            "\"archive_id\":${JSONObject.quote(it.archiveId)}," +
                            "\"tmdb_id\":${it.tmdbId}," +
                            "\"title\":${JSONObject.quote(it.title)}," +
                            "\"media_type\":${JSONObject.quote(it.mediaType)}," +
                            "\"genres\":[$genresJson]," +
                            "\"release_year\":${it.releaseYear}," +
                            "\"rating\":${it.rating}," +
                            "\"popularity_score\":${it.popularityScore}," +
                            "\"poster_url\":${JSONObject.quote(it.posterUrl)}," +
                            "\"backdrop_url\":${JSONObject.quote(it.backdropUrl)}," +
                            "\"stream_url\":${JSONObject.quote(it.streamUrl)}," +
                            "\"is_featured\":${it.isFeatured}," +
                            "\"is_valid\":true," +
                            "\"original_language\":${JSONObject.quote(it.originalLanguage)}," +
                            "\"production_countries\":[$countriesJson]}"
                    )
                }
                writer.write("],\"authors\":[")
                fullBundle.authors.forEachIndexed { idx, a ->
                    if (idx > 0) writer.write(",")
                    writer.write(
                        "{\"id\":${a.id},\"name\":${JSONObject.quote(a.name)}," +
                            "\"archive_id\":${JSONObject.quote(a.archiveId)}," +
                            "\"bio_hr\":${JSONObject.quote(a.bioHr)}," +
                            "\"photo_url\":${JSONObject.quote(a.photoUrl)}," +
                            "\"sort_order\":${a.sortOrder}}"
                    )
                }
                writer.write("],\"franchises\":[")
                fullBundle.franchises.forEachIndexed { idx, f ->
                    if (idx > 0) writer.write(",")
                    writer.write(
                        "{\"id\":${f.id},\"tmdb_collection_id\":${f.tmdbCollectionId}," +
                            "\"name\":${JSONObject.quote(f.name)}," +
                            "\"description_hr\":${JSONObject.quote(f.descriptionHr)}," +
                            "\"poster_url\":${JSONObject.quote(f.posterUrl)}," +
                            "\"backdrop_url\":${JSONObject.quote(f.backdropUrl)}," +
                            "\"movie_count\":${f.movieCount},\"sort_order\":${f.sortOrder}}"
                    )
                }
                writer.write("]}")
                writer.flush()
            }
        }
        val targetHome = File(dir, MIRROR_HOME_GZ_CACHE_FILE)
        if (targetHome.exists()) {
            try { targetHome.delete() } catch (_: Exception) { }
        }
        if (!tmpHome.renameTo(targetHome)) {
            tmpHome.copyTo(targetHome, overwrite = true)
            try { tmpHome.delete() } catch (_: Exception) { }
        }
    }

    private fun resolveEffectiveMirrorUrl(rawUrl: String): String {
        val trimmed = rawUrl.trim().trimEnd('/')
        if (trimmed.isBlank()) return ""
        return if (trimmed.endsWith(".json") || trimmed.endsWith(".json.gz")) {
            trimmed
        } else {
            "$trimmed/catalog.json.gz"
        }
    }

    private fun resolveHomeLiteMirrorUrl(fullMirrorUrl: String): String {
        return when {
            fullMirrorUrl.endsWith("/catalog.json.gz") ->
                fullMirrorUrl.removeSuffix("/catalog.json.gz") + "/catalog_home.json.gz"
            fullMirrorUrl.endsWith("/catalog.json") ->
                fullMirrorUrl.removeSuffix("/catalog.json") + "/catalog_home.json.gz"
            else -> ""
        }
    }

    /**
     * Faza 1 (Cold Start <1.5s): Ako na disku još nema spremljenog kataloga (prvo pokretanje ili nakon updatea),
     * prvo dohvaća lagani catalog_home.json.gz (~250 KB) kako bi korisnik odmah vidio početni ekran bez čekanja.
     */
    fun tryFastBootHomeMirror(): Boolean {
        if (catalogItems.isNotEmpty()) return true
        val rawMirrorUrl = BuildConfig.MIRROR_URL.trim()
        val mirrorKey = BuildConfig.MIRROR_API_KEY.trim()
        if (rawMirrorUrl.isBlank() || mirrorKey.isBlank()) return false

        val fullUrl = resolveEffectiveMirrorUrl(rawMirrorUrl)
        val homeUrl = resolveHomeLiteMirrorUrl(fullUrl)
        if (homeUrl.isBlank()) return false

        val dir = filesDirRef
        val tempFile = if (dir != null) File(dir, "$MIRROR_HOME_GZ_CACHE_FILE.tmp") else null
        var conn: HttpURLConnection? = null

        return try {
            reportSyncStatus("Brzo učitavanje početne stranice...")
            conn = (URL(homeUrl).openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 4_000
                readTimeout = 8_000
                setRequestProperty("X-App-Key", mirrorKey)
                setRequestProperty("Accept", "application/json, application/gzip, */*")
            }
            if (conn.responseCode !in 200..299) {
                return false
            }

            if (tempFile != null) {
                conn.inputStream.use { netIn ->
                    FileOutputStream(tempFile).use { fileOut ->
                        val buf = ByteArray(32 * 1024)
                        while (true) {
                            val n = netIn.read(buf)
                            if (n <= 0) break
                            fileOut.write(buf, 0, n)
                        }
                        fileOut.flush()
                    }
                }
                if (!tempFile.exists() || tempFile.length() < 16L) {
                    try { tempFile.delete() } catch (_: Exception) { }
                    return false
                }
                val bundle = FileInputStream(tempFile).use { fis ->
                    parseMirrorStream(openAutoDecompressStream(fis, forceGzipHint = false))
                }
                if (bundle.catalog.isEmpty()) {
                    try { tempFile.delete() } catch (_: Exception) { }
                    return false
                }
                val targetFile = File(dir, MIRROR_HOME_GZ_CACHE_FILE)
                if (targetFile.exists()) {
                    try { targetFile.delete() } catch (_: Exception) { }
                }
                if (!tempFile.renameTo(targetFile)) {
                    tempFile.copyTo(targetFile, overwrite = true)
                    try { tempFile.delete() } catch (_: Exception) { }
                }
                isHomeLiteLoadedOnly = true
                applyParsedMirrorBundle(bundle)
                reportSyncStatus("Početni katalog spreman (${bundle.catalog.size} naslova)")
                true
            } else {
                val hasGzipHeader = conn.contentEncoding?.contains("gzip", ignoreCase = true) == true
                val bundle = parseMirrorStream(openAutoDecompressStream(conn.inputStream, forceGzipHint = hasGzipHeader))
                if (bundle.catalog.isEmpty()) return false
                isHomeLiteLoadedOnly = true
                applyParsedMirrorBundle(bundle)
                true
            }
        } catch (_: Exception) {
            try { tempFile?.delete() } catch (_: Exception) { }
            false
        } finally {
            try { conn?.disconnect() } catch (_: Exception) { }
        }
    }

    private fun trySyncFromCloudflareMirror(): Boolean {
        lastSyncWasNotModified = false
        val rawMirrorUrl = BuildConfig.MIRROR_URL.trim()
        val mirrorKey = BuildConfig.MIRROR_API_KEY.trim()
        if (rawMirrorUrl.isBlank()) {
            reportSyncStatus("R2 greška: MIRROR_URL nije upisan u APK")
            return false
        }
        if (mirrorKey.isBlank()) {
            reportSyncStatus("R2 greška: MIRROR_API_KEY nije upisan u APK")
            return false
        }

        val mirrorUrl = resolveEffectiveMirrorUrl(rawMirrorUrl)
        if (!isHomeLiteLoadedOnly && catalogItems.size > 1500 && lastSyncWasNotModified) {
            return true
        }
        reportSyncStatus("Provjera ažuriranja kataloga...")

        val dir = filesDirRef
        val fullCacheFile = if (dir != null) File(dir, MIRROR_GZ_CACHE_FILE) else null
        val savedEtag = if (fullCacheFile != null && fullCacheFile.exists() && fullCacheFile.length() > 16L) {
            readCacheFile(MIRROR_ETAG_FILE)?.trim().orEmpty()
        } else {
            ""
        }
        val tempFile = if (dir != null) File(dir, "$MIRROR_GZ_CACHE_FILE.tmp") else null
        var conn: HttpURLConnection? = null

        return try {
            conn = (URL(mirrorUrl).openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 5_000
                readTimeout = 15_000
                setRequestProperty("X-App-Key", mirrorKey)
                setRequestProperty("Accept", "application/json, application/gzip, */*")
                if (savedEtag.isNotBlank() && catalogItems.isNotEmpty() && !isHomeLiteLoadedOnly) {
                    setRequestProperty("If-None-Match", savedEtag)
                }
            }
            val code = conn.responseCode

            // 304 Not Modified: katalog na R2 se nije mijenjao — izbjegavamo skidanje i dvostruko parsiranje!
            if (code == HttpURLConnection.HTTP_NOT_MODIFIED && catalogItems.isNotEmpty() && !isHomeLiteLoadedOnly) {
                lastSyncWasNotModified = true
                reportSyncStatus("Katalog je ažuran (${catalogItems.size} naslova)")
                return true
            }

            if (code !in 200..299) {
                val errBody = try {
                    conn.errorStream?.bufferedReader()?.use { it.readText() }?.take(60)?.trim().orEmpty()
                } catch (_: Exception) {
                    ""
                }
                reportSyncStatus("R2 HTTP $code ${if (errBody.isNotBlank()) "($errBody)" else ""} — brzi fallback...")
                return false
            }

            val newEtag = conn.getHeaderField("ETag")?.trim().orEmpty()

            if (tempFile != null) {
                reportSyncStatus("Preuzimanje punog R2 kataloga...")
                conn.inputStream.use { netIn ->
                    FileOutputStream(tempFile).use { fileOut ->
                        val buf = ByteArray(64 * 1024)
                        while (true) {
                            val n = netIn.read(buf)
                            if (n <= 0) break
                            fileOut.write(buf, 0, n)
                        }
                        fileOut.flush()
                    }
                }
                if (!tempFile.exists() || tempFile.length() < 16L) {
                    try { tempFile.delete() } catch (_: Exception) { }
                    reportSyncStatus("R2 datoteka je prazna — brzi fallback...")
                    return false
                }
                val sizeKb = tempFile.length() / 1024L
                reportSyncStatus("Indeksiranje kataloga (${sizeKb} KB)...")
                val bundle = FileInputStream(tempFile).use { fis ->
                    val stream = openAutoDecompressStream(fis, forceGzipHint = false)
                    parseMirrorStream(stream)
                }
                if (bundle.catalog.isEmpty()) {
                    try { tempFile.delete() } catch (_: Exception) { }
                    reportSyncStatus("R2 katalog ima 0 stavki — brzi fallback...")
                    return false
                }
                val targetFile = File(dir, MIRROR_GZ_CACHE_FILE)
                if (targetFile.exists()) {
                    try { targetFile.delete() } catch (_: Exception) { }
                }
                if (!tempFile.renameTo(targetFile)) {
                    tempFile.copyTo(targetFile, overwrite = true)
                    try { tempFile.delete() } catch (_: Exception) { }
                }
                if (newEtag.isNotBlank()) {
                    writeCacheFile(MIRROR_ETAG_FILE, newEtag)
                }
                try { dir?.let { saveCompactHomeCache(it, bundle) } } catch (_: Exception) { }
                try { File(dir, CATALOG_CACHE_FILE).delete() } catch (_: Exception) { }
                isHomeLiteLoadedOnly = false
                applyParsedMirrorBundle(bundle)
                reportSyncStatus("R2 spreman (${bundle.catalog.size} naslova)")
                true
            } else {
                val hasGzipHeader = conn.contentEncoding?.contains("gzip", ignoreCase = true) == true
                val stream = openAutoDecompressStream(conn.inputStream, forceGzipHint = hasGzipHeader)
                val bundle = parseMirrorStream(stream)
                if (bundle.catalog.isEmpty()) {
                    reportSyncStatus("R2 katalog ima 0 stavki — brzi fallback...")
                    return false
                }
                isHomeLiteLoadedOnly = false
                applyParsedMirrorBundle(bundle)
                reportSyncStatus("R2 spreman (${bundle.catalog.size} naslova)")
                true
            }
        } catch (e: Exception) {
            try { tempFile?.delete() } catch (_: Exception) { }
            reportSyncStatus("R2 mreža: ${e.javaClass.simpleName} — brzi fallback...")
            false
        } finally {
            try { conn?.disconnect() } catch (_: Exception) { }
        }
    }

    private fun parseMirrorStream(stream: InputStream): ParsedMirrorBundle {
        var catalogList: List<SupabaseCatalogItem> = emptyList()
        var authorsList: List<SupabaseAuthor> = emptyList()
        var franchisesList: List<SupabaseFranchise> = emptyList()
        var authorMoviesList: List<SupabaseAuthorMovie> = emptyList()
        var franchiseMoviesList: List<SupabaseFranchiseMovie> = emptyList()

        JsonReader(InputStreamReader(stream, Charsets.UTF_8)).use { reader ->
            reader.isLenient = true
            reader.beginObject()
            while (reader.hasNext()) {
                when (reader.nextName()) {
                    "catalog_items" -> {
                        if (reader.peek() == JsonToken.BEGIN_ARRAY) {
                            catalogList = readCatalogArrayStream(reader)
                        } else {
                            reader.skipValue()
                        }
                    }
                    "authors" -> {
                        if (reader.peek() == JsonToken.BEGIN_ARRAY) {
                            authorsList = readAuthorsArrayStream(reader)
                        } else {
                            reader.skipValue()
                        }
                    }
                    "franchises" -> {
                        if (reader.peek() == JsonToken.BEGIN_ARRAY) {
                            franchisesList = readFranchisesArrayStream(reader)
                        } else {
                            reader.skipValue()
                        }
                    }
                    "author_movies" -> {
                        if (reader.peek() == JsonToken.BEGIN_ARRAY) {
                            authorMoviesList = readAuthorMoviesArrayStream(reader)
                        } else {
                            reader.skipValue()
                        }
                    }
                    "franchise_movies" -> {
                        if (reader.peek() == JsonToken.BEGIN_ARRAY) {
                            franchiseMoviesList = readFranchiseMoviesArrayStream(reader)
                        } else {
                            reader.skipValue()
                        }
                    }
                    else -> reader.skipValue()
                }
            }
            reader.endObject()
        }

        return ParsedMirrorBundle(
            catalog = catalogList,
            authors = authorsList,
            franchises = franchisesList,
            authorMovies = authorMoviesList,
            franchiseMovies = franchiseMoviesList
        )
    }

    private fun JsonReader.nextStringSafe(defaultVal: String = ""): String {
        return when (peek()) {
            JsonToken.NULL -> {
                nextNull()
                defaultVal
            }
            JsonToken.STRING -> nextString()
            JsonToken.NUMBER -> nextString()
            JsonToken.BOOLEAN -> nextBoolean().toString()
            else -> {
                skipValue()
                defaultVal
            }
        }
    }

    private fun JsonReader.nextIntSafe(defaultVal: Int = 0): Int {
        return when (peek()) {
            JsonToken.NULL -> {
                nextNull()
                defaultVal
            }
            JsonToken.NUMBER -> try { nextInt() } catch (_: Exception) { nextDouble().toInt() }
            JsonToken.STRING -> nextString().toDoubleOrNull()?.toInt() ?: defaultVal
            else -> {
                skipValue()
                defaultVal
            }
        }
    }

    private fun JsonReader.nextLongSafe(defaultVal: Long = 0L): Long {
        return when (peek()) {
            JsonToken.NULL -> {
                nextNull()
                defaultVal
            }
            JsonToken.NUMBER -> try { nextLong() } catch (_: Exception) { nextDouble().toLong() }
            JsonToken.STRING -> nextString().toDoubleOrNull()?.toLong() ?: defaultVal
            else -> {
                skipValue()
                defaultVal
            }
        }
    }

    private fun JsonReader.nextDoubleSafe(defaultVal: Double = 0.0): Double {
        return when (peek()) {
            JsonToken.NULL -> {
                nextNull()
                defaultVal
            }
            JsonToken.NUMBER -> nextDouble()
            JsonToken.STRING -> nextString().toDoubleOrNull() ?: defaultVal
            else -> {
                skipValue()
                defaultVal
            }
        }
    }

    private fun JsonReader.nextBooleanSafe(defaultVal: Boolean = false): Boolean {
        return when (peek()) {
            JsonToken.NULL -> {
                nextNull()
                defaultVal
            }
            JsonToken.BOOLEAN -> nextBoolean()
            JsonToken.NUMBER -> nextInt() != 0
            JsonToken.STRING -> nextString().equals("true", ignoreCase = true)
            else -> {
                skipValue()
                defaultVal
            }
        }
    }

    private fun readCatalogArrayStream(reader: JsonReader): List<SupabaseCatalogItem> {
        val list = ArrayList<SupabaseCatalogItem>(16384)
        reader.beginArray()
        while (reader.hasNext()) {
            if (reader.peek() != JsonToken.BEGIN_OBJECT) {
                reader.skipValue()
                continue
            }
            var id = 0L
            var archiveId = ""
            var tmdbId = 0
            var title = ""
            var mediaType = "movie"
            var genres: List<String> = emptyList()
            var releaseYear = 0
            var rating = 0.0
            var popularityScore = 0.0
            var descriptionHr = ""
            var posterUrl = ""
            var backdropUrl = ""
            var streamUrl = ""
            var episodes: List<SupabaseEpisodeItem> = emptyList()
            var isFeatured = false
            var isValid = true
            var tmdbRuntime = 0
            var archiveRuntime = 0
            var originalLanguage = ""
            var productionCountries: List<String> = emptyList()

            reader.beginObject()
            while (reader.hasNext()) {
                when (reader.nextName()) {
                    "id" -> id = reader.nextLongSafe()
                    "archive_id" -> archiveId = reader.nextStringSafe()
                    "tmdb_id" -> tmdbId = reader.nextIntSafe()
                    "title" -> title = reader.nextStringSafe()
                    "media_type" -> mediaType = reader.nextStringSafe("movie")
                    "genres" -> {
                        if (reader.peek() == JsonToken.BEGIN_ARRAY) {
                            val gList = ArrayList<String>(4)
                            reader.beginArray()
                            while (reader.hasNext()) {
                                val g = reader.nextStringSafe()
                                if (g.isNotBlank()) gList.add(g)
                            }
                            reader.endArray()
                            genres = gList
                        } else {
                            reader.skipValue()
                        }
                    }
                    "release_year" -> releaseYear = reader.nextIntSafe()
                    "rating" -> rating = reader.nextDoubleSafe()
                    "popularity_score" -> popularityScore = reader.nextDoubleSafe()
                    "description_hr" -> descriptionHr = reader.nextStringSafe()
                    "poster_url" -> posterUrl = reader.nextStringSafe()
                    "backdrop_url" -> backdropUrl = reader.nextStringSafe()
                    "stream_url" -> streamUrl = reader.nextStringSafe()
                    "episodes" -> {
                        if (reader.peek() == JsonToken.BEGIN_ARRAY) {
                            episodes = readEpisodesArrayStream(reader)
                        } else {
                            reader.skipValue()
                        }
                    }
                    "is_featured" -> isFeatured = reader.nextBooleanSafe(false)
                    "is_valid" -> isValid = reader.nextBooleanSafe(true)
                    "tmdb_runtime" -> tmdbRuntime = reader.nextIntSafe()
                    "archive_runtime" -> archiveRuntime = reader.nextIntSafe()
                    "original_language" -> originalLanguage = reader.nextStringSafe().trim().lowercase()
                    "production_countries" -> {
                        if (reader.peek() == JsonToken.BEGIN_ARRAY) {
                            val cList = ArrayList<String>(3)
                            reader.beginArray()
                            while (reader.hasNext()) {
                                val c = reader.nextStringSafe().trim().uppercase()
                                if (c.isNotBlank()) cList.add(c)
                            }
                            reader.endArray()
                            productionCountries = cList
                        } else {
                            reader.skipValue()
                        }
                    }
                    else -> reader.skipValue()
                }
            }
            reader.endObject()

            if (!isValid) continue
            val item = SupabaseCatalogItem(
                id = id,
                archiveId = archiveId,
                tmdbId = tmdbId,
                title = title,
                mediaType = mediaType,
                genres = genres,
                releaseYear = releaseYear,
                rating = rating,
                popularityScore = popularityScore,
                descriptionHr = descriptionHr,
                posterUrl = posterUrl,
                backdropUrl = backdropUrl,
                streamUrl = streamUrl,
                episodes = episodes,
                isFeatured = isFeatured,
                isValid = isValid,
                tmdbRuntime = tmdbRuntime,
                archiveRuntime = archiveRuntime,
                originalLanguage = originalLanguage,
                productionCountries = productionCountries
            )
            if (isFalsePositiveCatalogItem(item)) continue
            list.add(item)
        }
        reader.endArray()
        return list
    }

    private fun readEpisodesArrayStream(reader: JsonReader): List<SupabaseEpisodeItem> {
        val list = ArrayList<SupabaseEpisodeItem>()
        var idx = 0
        reader.beginArray()
        while (reader.hasNext()) {
            if (reader.peek() != JsonToken.BEGIN_OBJECT) {
                reader.skipValue()
                continue
            }
            idx++
            var season = 1
            var episode = idx
            var title = "Epizoda $idx"
            var url = ""
            var duration = ""
            var fallbackUrl = ""

            reader.beginObject()
            while (reader.hasNext()) {
                when (reader.nextName()) {
                    "season" -> season = reader.nextIntSafe(1).coerceAtLeast(1)
                    "episode" -> episode = reader.nextIntSafe(idx)
                    "title" -> title = reader.nextStringSafe("Epizoda $idx")
                    "url" -> url = reader.nextStringSafe()
                    "duration" -> duration = reader.nextStringSafe()
                    "fallback_url" -> fallbackUrl = reader.nextStringSafe()
                    else -> reader.skipValue()
                }
            }
            reader.endObject()

            if (url.isNotBlank()) {
                list.add(
                    SupabaseEpisodeItem(
                        season = season,
                        episode = episode,
                        title = title,
                        url = url,
                        duration = duration,
                        fallbackUrl = fallbackUrl
                    )
                )
            }
        }
        reader.endArray()
        return list
    }

    private fun readAuthorsArrayStream(reader: JsonReader): List<SupabaseAuthor> {
        val list = ArrayList<SupabaseAuthor>(128)
        reader.beginArray()
        while (reader.hasNext()) {
            if (reader.peek() != JsonToken.BEGIN_OBJECT) {
                reader.skipValue()
                continue
            }
            var id = 0L
            var name = ""
            var archiveId = ""
            var bioHr = ""
            var photoUrl = ""
            var sortOrder = 999

            reader.beginObject()
            while (reader.hasNext()) {
                when (reader.nextName()) {
                    "id" -> id = reader.nextLongSafe()
                    "name" -> name = reader.nextStringSafe()
                    "archive_id" -> archiveId = reader.nextStringSafe()
                    "bio_hr" -> bioHr = reader.nextStringSafe()
                    "photo_url" -> photoUrl = reader.nextStringSafe()
                    "sort_order" -> sortOrder = reader.nextIntSafe(999)
                    else -> reader.skipValue()
                }
            }
            reader.endObject()
            list.add(SupabaseAuthor(id, name, archiveId, bioHr, photoUrl, sortOrder))
        }
        reader.endArray()
        return list
    }

    private fun readAuthorMoviesArrayStream(reader: JsonReader): List<SupabaseAuthorMovie> {
        val list = ArrayList<SupabaseAuthorMovie>(1024)
        reader.beginArray()
        while (reader.hasNext()) {
            if (reader.peek() != JsonToken.BEGIN_OBJECT) {
                reader.skipValue()
                continue
            }
            var id = 0L
            var authorId = 0L
            var title = ""
            var releaseYear = 0
            var streamUrl = ""
            var posterUrl = ""
            var descriptionHr = ""

            reader.beginObject()
            while (reader.hasNext()) {
                when (reader.nextName()) {
                    "id" -> id = reader.nextLongSafe()
                    "author_id" -> authorId = reader.nextLongSafe()
                    "title" -> title = reader.nextStringSafe()
                    "release_year" -> releaseYear = reader.nextIntSafe()
                    "stream_url" -> streamUrl = reader.nextStringSafe()
                    "poster_url" -> posterUrl = reader.nextStringSafe()
                    "description_hr" -> descriptionHr = reader.nextStringSafe()
                    else -> reader.skipValue()
                }
            }
            reader.endObject()
            list.add(SupabaseAuthorMovie(id, authorId, title, releaseYear, streamUrl, posterUrl, descriptionHr))
        }
        reader.endArray()
        return list
    }

    private fun readFranchisesArrayStream(reader: JsonReader): List<SupabaseFranchise> {
        val list = ArrayList<SupabaseFranchise>(128)
        reader.beginArray()
        while (reader.hasNext()) {
            if (reader.peek() != JsonToken.BEGIN_OBJECT) {
                reader.skipValue()
                continue
            }
            var id = 0L
            var tmdbCollectionId = 0L
            var name = ""
            var descriptionHr = ""
            var posterUrl = ""
            var backdropUrl = ""
            var movieCount = 0
            var sortOrder = 999

            reader.beginObject()
            while (reader.hasNext()) {
                when (reader.nextName()) {
                    "id" -> id = reader.nextLongSafe()
                    "tmdb_collection_id" -> tmdbCollectionId = reader.nextLongSafe()
                    "name" -> name = reader.nextStringSafe()
                    "description_hr" -> descriptionHr = reader.nextStringSafe()
                    "poster_url" -> posterUrl = reader.nextStringSafe()
                    "backdrop_url" -> backdropUrl = reader.nextStringSafe()
                    "movie_count" -> movieCount = reader.nextIntSafe()
                    "sort_order" -> sortOrder = reader.nextIntSafe(999)
                    else -> reader.skipValue()
                }
            }
            reader.endObject()
            list.add(SupabaseFranchise(id, tmdbCollectionId, name, descriptionHr, posterUrl, backdropUrl, movieCount, sortOrder))
        }
        reader.endArray()
        return list
    }

    private fun readFranchiseMoviesArrayStream(reader: JsonReader): List<SupabaseFranchiseMovie> {
        val list = ArrayList<SupabaseFranchiseMovie>(512)
        var idx = 0
        reader.beginArray()
        while (reader.hasNext()) {
            if (reader.peek() != JsonToken.BEGIN_OBJECT) {
                reader.skipValue()
                continue
            }
            idx++
            var id = 0L
            var franchiseId = 0L
            var tmdbId = 0
            var title = ""
            var releaseYear = 0
            var streamUrl = ""
            var posterUrl = ""
            var backdropUrl = ""
            var descriptionHr = ""
            var rating = 0.0
            var chronologicalOrder = idx

            reader.beginObject()
            while (reader.hasNext()) {
                when (reader.nextName()) {
                    "id" -> id = reader.nextLongSafe()
                    "franchise_id" -> franchiseId = reader.nextLongSafe()
                    "tmdb_id" -> tmdbId = reader.nextIntSafe()
                    "title" -> title = reader.nextStringSafe()
                    "release_year" -> releaseYear = reader.nextIntSafe()
                    "stream_url" -> streamUrl = reader.nextStringSafe()
                    "poster_url" -> posterUrl = reader.nextStringSafe()
                    "backdrop_url" -> backdropUrl = reader.nextStringSafe()
                    "description_hr" -> descriptionHr = reader.nextStringSafe()
                    "rating" -> rating = reader.nextDoubleSafe()
                    "chronological_order" -> chronologicalOrder = reader.nextIntSafe(idx)
                    else -> reader.skipValue()
                }
            }
            reader.endObject()
            list.add(
                SupabaseFranchiseMovie(
                    id, franchiseId, tmdbId, title, releaseYear, streamUrl,
                    posterUrl, backdropUrl, descriptionHr, rating, chronologicalOrder
                )
            )
        }
        reader.endArray()
        return list
    }

    private val syncLock = Any()

    suspend fun ensureFullCatalogLoaded(): Boolean = withContext(Dispatchers.IO) {
        if (!isHomeLiteLoadedOnly && catalogItems.size > 1500) return@withContext true
        synchronized(syncLock) {
            if (!isHomeLiteLoadedOnly && catalogItems.size > 1500) return@synchronized true
            if (hasFullDiskCache() && loadFullDiskCacheInBackground()) {
                return@synchronized true
            }
            trySyncFromCloudflareMirror()
        }
    }

    suspend fun syncFromSupabase(): Boolean = withContext(Dispatchers.IO) {
        synchronized(syncLock) {
            if (trySyncFromCloudflareMirror()) {
                return@synchronized true
            }

        var anySuccess = false

        val catalogArr = fetchJsonArrayPage(
            "catalog_items?select=$CATALOG_ULTRA_LITE_COLUMNS&is_valid=eq.true&order=popularity_score.desc",
            0,
            999
        )
        if (catalogArr != null && catalogArr.length() > 0) {
            writeCacheFile(CATALOG_CACHE_FILE, catalogArr.toString())
            updateCatalogMemory(parseCatalogArray(catalogArr))
            anySuccess = true
        }

        val authorsArr = fetchJsonArrayPage("authors?select=*&order=sort_order.asc", 0, 199)
        if (authorsArr != null && authorsArr.length() > 0) {
            writeCacheFile(AUTHORS_CACHE_FILE, authorsArr.toString())
            authors = parseAuthorsArray(authorsArr)
            anySuccess = true
        }

        val franchisesArr = fetchJsonArrayPage("franchises?select=*&order=sort_order.asc", 0, 199)
        if (franchisesArr != null && franchisesArr.length() > 0) {
            writeCacheFile(FRANCHISES_CACHE_FILE, franchisesArr.toString())
            franchises = parseFranchisesArray(franchisesArr)
            anySuccess = true
        }

            anySuccess || catalogItems.isNotEmpty()
        }
    }

    suspend fun loadItemDescription(archiveId: String): String = withContext(Dispatchers.IO) {
        val cleanId = archiveId.substringBefore(",tmdb-").trim()
        descriptionByArchiveId[archiveId]?.takeIf { it.isNotBlank() }?.let { return@withContext it }
        descriptionByArchiveId[cleanId]?.takeIf { it.isNotBlank() }?.let { return@withContext it }

        try {
            val encodedId = URLEncoder.encode(archiveId, "UTF-8")
            var arr = fetchJsonArrayPage("catalog_items?select=description_hr&archive_id=eq.$encodedId&limit=1", 0, 0)
            if ((arr == null || arr.length() == 0) && cleanId != archiveId) {
                val encodedClean = URLEncoder.encode(cleanId, "UTF-8")
                arr = fetchJsonArrayPage("catalog_items?select=description_hr&archive_id=eq.$encodedClean&limit=1", 0, 0)
            }
            val desc = arr?.optJSONObject(0)?.optString("description_hr", "")?.trim().orEmpty()
            if (desc.isNotEmpty()) {
                if (descriptionByArchiveId.size > 50) descriptionByArchiveId.clear()
                descriptionByArchiveId[archiveId] = desc
                descriptionByArchiveId[cleanId] = desc
            }
            desc
        } catch (_: Exception) {
            ""
        }
    }

    suspend fun loadAuthorMoviesById(authorId: Long): List<SupabaseAuthorMovie> = withContext(Dispatchers.IO) {
        authorMoviesByAuthorId[authorId]?.takeIf { it.isNotEmpty() }?.let { return@withContext it }
        try {
            val arr = fetchAllPaginated("author_movies?select=*&author_id=eq.$authorId&order=release_year.desc")
            val parsed = if (arr != null) parseAuthorMoviesArray(arr) else emptyList()
            if (parsed.isNotEmpty()) {
                if (authorMoviesByAuthorId.size > 8) {
                    authorMoviesByAuthorId.clear()
                    authorMovieByStreamUrl.clear()
                }
                authorMoviesByAuthorId[authorId] = parsed
                for (m in parsed) {
                    if (m.streamUrl.isNotBlank()) {
                        authorMovieByStreamUrl[m.streamUrl] = m
                    }
                    if (m.posterUrl.isNotBlank()) {
                        val lowerTitle = m.title.lowercase().trim()
                        posterByTitle[lowerTitle] = m.posterUrl
                        posterByTitle[lowerTitle.replace(Regex("\\(\\d{4}\\)"), "").trim()] = m.posterUrl
                    }
                }
            }
            parsed
        } catch (_: Exception) {
            emptyList()
        }
    }

    suspend fun loadFranchiseMoviesById(franchiseId: Long): List<SupabaseFranchiseMovie> = withContext(Dispatchers.IO) {
        franchiseMoviesByFranchiseId[franchiseId]?.takeIf { it.isNotEmpty() }?.let { return@withContext it }
        try {
            val arr = fetchAllPaginated(
                "franchise_movies?select=*&franchise_id=eq.$franchiseId&order=chronological_order.asc"
            )
            val parsed = if (arr != null) parseFranchiseMoviesArray(arr) else emptyList()
            if (parsed.isNotEmpty()) {
                if (franchiseMoviesByFranchiseId.size > 10) {
                    franchiseMoviesByFranchiseId.clear()
                    franchiseMovieByStreamUrl.clear()
                }
                franchiseMoviesByFranchiseId[franchiseId] = parsed
                for (m in parsed) {
                    if (m.streamUrl.isNotBlank()) {
                        franchiseMovieByStreamUrl[m.streamUrl] = m
                    }
                    if (m.posterUrl.isNotBlank()) {
                        val lowerTitle = m.title.lowercase().trim()
                        posterByTitle[lowerTitle] = m.posterUrl
                        posterByTitle[lowerTitle.replace(Regex("\\(\\d{4}\\)"), "").trim()] = m.posterUrl
                    }
                }
            }
            parsed
        } catch (_: Exception) {
            emptyList()
        }
    }

    suspend fun loadSeriesEpisodes(archiveId: String): List<SupabaseEpisodeItem> = withContext(Dispatchers.IO) {
        val cleanId = archiveId.substringBefore(",tmdb-").trim()
        episodesByArchiveId[archiveId]?.takeIf { it.isNotEmpty() }?.let { return@withContext it }
        episodesByArchiveId[cleanId]?.takeIf { it.isNotEmpty() }?.let { return@withContext it }

        try {
            val encodedFull = URLEncoder.encode(archiveId, "UTF-8")
            var arr = fetchJsonArrayPage("catalog_items?select=episodes&archive_id=eq.$encodedFull&limit=1", 0, 0)
            if ((arr == null || arr.length() == 0) && cleanId != archiveId) {
                val encodedClean = URLEncoder.encode(cleanId, "UTF-8")
                arr = fetchJsonArrayPage("catalog_items?select=episodes&archive_id=eq.$encodedClean&limit=1", 0, 0)
            }
            val obj = arr?.optJSONObject(0)
            val parsed = parseEpisodesArray(obj?.optJSONArray("episodes"))
            if (parsed.isNotEmpty()) {
                if (episodesByArchiveId.size > 12) episodesByArchiveId.clear()
                episodesByArchiveId[archiveId] = parsed
                episodesByArchiveId[cleanId] = parsed
            }
            parsed
        } catch (_: Exception) {
            emptyList()
        }
    }

    fun trimMemoryCaches() {
        episodesByArchiveId.clear()
        descriptionByArchiveId.clear()
        if (authorMoviesByAuthorId.size > 3) {
            authorMoviesByAuthorId.clear()
            authorMovieByStreamUrl.clear()
        }
        if (franchiseMoviesByFranchiseId.size > 3) {
            franchiseMoviesByFranchiseId.clear()
            franchiseMovieByStreamUrl.clear()
        }
        val cDir = cacheDirRef ?: return
        try {
            val now = System.currentTimeMillis()
            val maxAgeMs = 20 * 60 * 1000L
            cDir.listFiles()?.forEach { f ->
                if (f.name.startsWith("parallel_stream_")) {
                    f.deleteRecursively()
                } else if (f.isFile && (now - f.lastModified()) > maxAgeMs) {
                    f.delete()
                }
            }
        } catch (_: Exception) {
        }
    }

    private fun updateCatalogMemory(items: List<SupabaseCatalogItem>) {
        val validItems = items.filter { it.isValid && !isFalsePositiveCatalogItem(it) }
        catalogItems = validItems

        val nextByArchive = HashMap<String, SupabaseCatalogItem>(validItems.size)
        val nextByStream = HashMap<String, SupabaseCatalogItem>(validItems.size)
        val nextPosterById = HashMap<String, String>(validItems.size)

        for (item in validItems) {
            nextByArchive[item.archiveId] = item
            val baseId = item.archiveId.substringBefore(",tmdb-").trim()
            if (baseId.isNotEmpty() && !nextByArchive.containsKey(baseId)) {
                nextByArchive[baseId] = item
            }

            if (item.streamUrl.isNotBlank()) {
                nextByStream[item.streamUrl] = item
            }
            for (ep in item.episodes) {
                if (ep.url.isNotBlank()) nextByStream[ep.url] = item
                if (ep.fallbackUrl.isNotBlank()) nextByStream[ep.fallbackUrl] = item
            }
            if (item.posterUrl.isNotBlank()) {
                nextPosterById[item.archiveId] = item.posterUrl
                if (baseId.isNotEmpty() && !nextPosterById.containsKey(baseId)) {
                    nextPosterById[baseId] = item.posterUrl
                }
                val lowerTitle = item.title.lowercase().trim()
                posterByTitle[lowerTitle] = item.posterUrl
                val strippedTitle = lowerTitle.replace(Regex("\\(\\d{4}\\)"), "").trim()
                if (strippedTitle.isNotEmpty()) {
                    posterByTitle[strippedTitle] = item.posterUrl
                }
            }
        }

        itemByArchiveId.clear()
        itemByArchiveId.putAll(nextByArchive)
        itemByStreamUrl.clear()
        itemByStreamUrl.putAll(nextByStream)
        posterByArchiveId.clear()
        posterByArchiveId.putAll(nextPosterById)
    }

    private fun isFalsePositiveCatalogItem(item: SupabaseCatalogItem): Boolean {
        val junkBlob = "${item.archiveId}${item.streamUrl}"
        if (JUNK_MEDIA_REGEX.containsMatchIn(junkBlob)) return true

        val isShortCartoon = item.genres.any { it in SHORT_CARTOON_GENRES } ||
            item.title.contains("kratki", ignoreCase = true)

        if (item.mediaType == "series" && !item.streamUrl.startsWith("http")) {
            return true
        }

        if (item.mediaType == "movie" && item.archiveRuntime > 0) {
            if (item.tmdbRuntime >= 65) {
                val minAllowed = (item.tmdbRuntime * 0.72).toInt()
                val maxAllowed = (item.tmdbRuntime * 1.30).toInt()
                if (item.archiveRuntime !in minAllowed..maxAllowed) return true
            } else if (item.archiveRuntime < 45 && !isShortCartoon) {
                return true
            }
        }
        return false
    }

    fun getCatalogItems(): List<SupabaseCatalogItem> = catalogItems

    fun hideEmptySeriesFromMemory(archiveId: String) {
        val cleanId = archiveId.substringBefore(",tmdb-").trim()
        catalogItems = catalogItems.filterNot {
            it.mediaType == "series" && (it.archiveId == archiveId || it.archiveId.substringBefore(",tmdb-").trim() == cleanId)
        }
        itemByArchiveId.remove(archiveId)
        itemByArchiveId.remove(cleanId)
    }
    fun getAuthors(): List<SupabaseAuthor> = authors
    fun getFranchises(): List<SupabaseFranchise> = franchises

    fun getAuthorWithMovies(authorName: String): Pair<SupabaseAuthor?, List<SupabaseAuthorMovie>> {
        val author = authors.find { it.name.equals(authorName, ignoreCase = true) }
        val movies = if (author != null) {
            authorMoviesByAuthorId[author.id].orEmpty().sortedByDescending { it.releaseYear }
        } else {
            emptyList()
        }
        return author to movies
    }

    fun getFranchiseWithMovies(franchiseName: String): Pair<SupabaseFranchise?, List<SupabaseFranchiseMovie>> {
        val franchise = franchises.find { it.name.equals(franchiseName, ignoreCase = true) }
        val movies = if (franchise != null) {
            franchiseMoviesByFranchiseId[franchise.id].orEmpty().sortedBy { it.chronologicalOrder }
        } else {
            emptyList()
        }
        return franchise to movies
    }

    fun getCatalogItem(archiveId: String): SupabaseCatalogItem? {
        val cleanId = archiveId.substringBefore(",tmdb-").trim()
        val base = itemByArchiveId[archiveId] ?: itemByArchiveId[cleanId] ?: return null
        val cachedEps = episodesByArchiveId[base.archiveId] ?: episodesByArchiveId[cleanId]
        val cachedDesc = descriptionByArchiveId[base.archiveId] ?: descriptionByArchiveId[cleanId]
        return base.copy(
            episodes = if (!cachedEps.isNullOrEmpty()) cachedEps else base.episodes,
            descriptionHr = cachedDesc?.takeIf { it.isNotBlank() } ?: base.descriptionHr
        )
    }

    fun findCatalogItemByStreamUrl(streamUrl: String): SupabaseCatalogItem? {
        val base = itemByStreamUrl[streamUrl] ?: return null
        val cachedEps = episodesByArchiveId[base.archiveId]
        val cachedDesc = descriptionByArchiveId[base.archiveId]
        return base.copy(
            episodes = if (!cachedEps.isNullOrEmpty()) cachedEps else base.episodes,
            descriptionHr = cachedDesc?.takeIf { it.isNotBlank() } ?: base.descriptionHr
        )
    }

    fun findByStreamUrl(streamUrl: String): Pair<String, String>? {
        franchiseMovieByStreamUrl[streamUrl]?.let {
            return it.posterUrl to it.descriptionHr
        }
        authorMovieByStreamUrl[streamUrl]?.let {
            return it.posterUrl to it.descriptionHr
        }
        itemByStreamUrl[streamUrl]?.let {
            val desc = descriptionByArchiveId[it.archiveId] ?: it.descriptionHr
            return it.posterUrl to desc
        }
        return null
    }

    fun getCachedPoster(archiveId: String, title: String): String? {
        posterByArchiveId[archiveId]?.takeIf { it.isNotBlank() }?.let { return it }

        val cleanId = archiveId.substringBefore(",tmdb-").trim()
        posterByArchiveId[cleanId]?.takeIf { it.isNotBlank() }?.let { return it }

        val lowerTitle = title.lowercase().trim()
        posterByTitle[lowerTitle]?.takeIf { it.isNotBlank() }?.let { return it }

        val cleanTitle = lowerTitle.replace(Regex("\\(\\d{4}\\)"), "").trim()
        posterByTitle[cleanTitle]?.takeIf { it.isNotBlank() }?.let { return it }

        return null
    }

    private fun fetchAllPaginated(endpointWithQuery: String): JSONArray? {
        val combined = JSONArray()
        val pageSize = 1000
        var offset = 0
        var anyRequestSucceeded = false

        while (true) {
            var batch: JSONArray? = null
            for (attempt in 1..2) {
                batch = fetchJsonArrayPage(endpointWithQuery, offset, offset + pageSize - 1)
                if (batch != null) break
                try {
                    Thread.sleep(400L * attempt)
                } catch (_: Exception) {
                }
            }
            if (batch == null) break

            anyRequestSucceeded = true
            for (i in 0 until batch.length()) {
                combined.put(batch.get(i))
            }
            if (batch.length() < pageSize) {
                break
            }
            offset += pageSize
            if (offset >= 5000) break
        }
        return if (anyRequestSucceeded) combined else null
    }

    private fun fetchJsonArrayPage(endpointWithQuery: String, rangeStart: Int, rangeEnd: Int): JSONArray? {
        var conn: HttpURLConnection? = null
        return try {
            val url = URL("$SUPABASE_REST_URL/$endpointWithQuery")
            conn = url.openConnection() as HttpURLConnection
            conn.requestMethod = "GET"
            conn.setRequestProperty("apikey", SUPABASE_PUBLISHABLE_KEY)
            conn.setRequestProperty("Accept", "application/json")
            conn.setRequestProperty("Accept-Encoding", "gzip")
            conn.setRequestProperty("Range-Unit", "items")
            conn.setRequestProperty("Range", "$rangeStart-$rangeEnd")
            conn.connectTimeout = 4000
            conn.readTimeout = 6000

            val code = conn.responseCode
            if (code == 200 || code == 206) {
                val encoding = conn.contentEncoding
                val inputStream = if (encoding != null && encoding.contains("gzip", ignoreCase = true)) {
                    GZIPInputStream(conn.inputStream)
                } else {
                    conn.inputStream
                }
                val body = inputStream.bufferedReader().use { it.readText() }
                JSONArray(body)
            } else {
                null
            }
        } catch (e: Exception) {
            e.printStackTrace()
            null
        } finally {
            try { conn?.disconnect() } catch (_: Exception) {}
        }
    }

    private fun parseEpisodesArray(epsArr: JSONArray?): List<SupabaseEpisodeItem> {
        if (epsArr == null || epsArr.length() == 0) return emptyList()
        val episodes = ArrayList<SupabaseEpisodeItem>(epsArr.length())
        for (e in 0 until epsArr.length()) {
            val epObj = epsArr.optJSONObject(e) ?: continue
            val epUrl = epObj.optString("url", "")
            if (epUrl.isNotBlank()) {
                episodes.add(
                    SupabaseEpisodeItem(
                        season = epObj.optInt("season", 1).coerceAtLeast(1),
                        episode = epObj.optInt("episode", e + 1),
                        title = epObj.optString("title", "Epizoda ${e + 1}"),
                        url = epUrl,
                        duration = epObj.optString("duration", ""),
                        fallbackUrl = epObj.optString("fallback_url", "")
                    )
                )
            }
        }
        return episodes
    }

    private fun parseCatalogArray(arr: JSONArray): List<SupabaseCatalogItem> {
        val list = ArrayList<SupabaseCatalogItem>(arr.length())
        for (i in 0 until arr.length()) {
            val obj = arr.optJSONObject(i) ?: continue
            val isValid = obj.optBoolean("is_valid", true)
            if (!isValid) continue

            val genresArr = obj.optJSONArray("genres")
            val genres = mutableListOf<String>()
            if (genresArr != null) {
                for (g in 0 until genresArr.length()) {
                    genresArr.optString(g)?.takeIf { it.isNotBlank() }?.let { genres.add(it) }
                }
            }

            val item = SupabaseCatalogItem(
                id = obj.optLong("id"),
                archiveId = obj.optString("archive_id", ""),
                tmdbId = obj.optInt("tmdb_id", 0),
                title = obj.optString("title", ""),
                mediaType = obj.optString("media_type", "movie"),
                genres = genres,
                releaseYear = obj.optInt("release_year", 0),
                rating = obj.optDouble("rating", 0.0),
                popularityScore = obj.optDouble("popularity_score", 0.0),
                descriptionHr = obj.optString("description_hr", ""),
                posterUrl = obj.optString("poster_url", ""),
                backdropUrl = obj.optString("backdrop_url", ""),
                streamUrl = obj.optString("stream_url", ""),
                episodes = parseEpisodesArray(obj.optJSONArray("episodes")),
                isFeatured = obj.optBoolean("is_featured", false),
                isValid = isValid,
                tmdbRuntime = obj.optInt("tmdb_runtime", 0),
                archiveRuntime = obj.optInt("archive_runtime", 0),
                originalLanguage = obj.optString("original_language", "").trim().lowercase(),
                productionCountries = obj.optJSONArray("production_countries")?.let { cArr ->
                    (0 until cArr.length()).mapNotNull { idx ->
                        cArr.optString(idx, "").trim().uppercase().takeIf { it.isNotBlank() }
                    }
                } ?: emptyList()
            )
            if (isFalsePositiveCatalogItem(item)) continue
            list.add(item)
        }
        return list
    }

    private fun parseAuthorsArray(arr: JSONArray): List<SupabaseAuthor> {
        val list = ArrayList<SupabaseAuthor>(arr.length())
        for (i in 0 until arr.length()) {
            val obj = arr.optJSONObject(i) ?: continue
            list.add(
                SupabaseAuthor(
                    id = obj.optLong("id"),
                    name = obj.optString("name", ""),
                    archiveId = obj.optString("archive_id", ""),
                    bioHr = obj.optString("bio_hr", ""),
                    photoUrl = obj.optString("photo_url", ""),
                    sortOrder = obj.optInt("sort_order", 999)
                )
            )
        }
        return list
    }

    private fun parseAuthorMoviesArray(arr: JSONArray): List<SupabaseAuthorMovie> {
        val list = ArrayList<SupabaseAuthorMovie>(arr.length())
        for (i in 0 until arr.length()) {
            val obj = arr.optJSONObject(i) ?: continue
            list.add(
                SupabaseAuthorMovie(
                    id = obj.optLong("id"),
                    authorId = obj.optLong("author_id"),
                    title = obj.optString("title", ""),
                    releaseYear = obj.optInt("release_year", 0),
                    streamUrl = obj.optString("stream_url", ""),
                    posterUrl = obj.optString("poster_url", ""),
                    descriptionHr = obj.optString("description_hr", "")
                )
            )
        }
        return list
    }

    private fun parseFranchisesArray(arr: JSONArray): List<SupabaseFranchise> {
        val list = ArrayList<SupabaseFranchise>(arr.length())
        for (i in 0 until arr.length()) {
            val obj = arr.optJSONObject(i) ?: continue
            list.add(
                SupabaseFranchise(
                    id = obj.optLong("id"),
                    tmdbCollectionId = obj.optLong("tmdb_collection_id"),
                    name = obj.optString("name", ""),
                    descriptionHr = obj.optString("description_hr", ""),
                    posterUrl = obj.optString("poster_url", ""),
                    backdropUrl = obj.optString("backdrop_url", ""),
                    movieCount = obj.optInt("movie_count", 0),
                    sortOrder = obj.optInt("sort_order", 999)
                )
            )
        }
        return list
    }

    private fun parseFranchiseMoviesArray(arr: JSONArray): List<SupabaseFranchiseMovie> {
        val list = ArrayList<SupabaseFranchiseMovie>(arr.length())
        for (i in 0 until arr.length()) {
            val obj = arr.optJSONObject(i) ?: continue
            list.add(
                SupabaseFranchiseMovie(
                    id = obj.optLong("id"),
                    franchiseId = obj.optLong("franchise_id"),
                    tmdbId = obj.optInt("tmdb_id", 0),
                    title = obj.optString("title", ""),
                    releaseYear = obj.optInt("release_year", 0),
                    streamUrl = obj.optString("stream_url", ""),
                    posterUrl = obj.optString("poster_url", ""),
                    backdropUrl = obj.optString("backdrop_url", ""),
                    descriptionHr = obj.optString("description_hr", ""),
                    rating = obj.optDouble("rating", 0.0),
                    chronologicalOrder = obj.optInt("chronological_order", i + 1)
                )
            )
        }
        return list
    }
}
