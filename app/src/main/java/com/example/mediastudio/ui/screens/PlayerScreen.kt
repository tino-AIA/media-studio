package com.example.mediastudio.ui.screens

import android.app.Activity
import android.content.Context
import android.content.pm.ActivityInfo
import android.view.KeyEvent
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.FrameLayout
import androidx.activity.compose.BackHandler
import androidx.annotation.OptIn
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.focusable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.TrackSelectionOverride
import androidx.media3.common.util.UnstableApi
import androidx.media3.database.StandaloneDatabaseProvider
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.datasource.cache.CacheDataSource
import androidx.media3.datasource.cache.LeastRecentlyUsedCacheEvictor
import androidx.media3.datasource.cache.SimpleCache
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.exoplayer.upstream.DefaultAllocator
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.media3.ui.PlayerView
import com.example.mediastudio.data.api.ArchiveMetadataModule
import com.example.mediastudio.data.api.StreamPrewarmManager
import com.example.mediastudio.data.api.SupabaseCatalogItem
import com.example.mediastudio.data.api.SupabaseRepository
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLDecoder
import java.net.URLEncoder
import java.nio.charset.Charset
import java.util.Locale
import java.util.zip.GZIPInputStream
import kotlin.math.abs
import kotlin.math.roundToLong

private const val SUBTITLES_SUPABASE_URL = "https://hhuntwcmoqburmxzxdhb.supabase.co/rest/v1"
private const val SUBTITLES_SUPABASE_KEY = "sb_publishable_slQrGiZS2J0TdHoksC7cug_7jw3JoQ4"
private const val STREAM_USER_AGENT =
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"

private val UNWANTED_CLIP_REGEX = Regex(
    "(?i)(?:\\b(?:trailer|sample|teaser|preview|promo|commentary|subtlet|review|" +
        "extras?|featurettes?|interviews?|bloopers?|outtakes?|stills?|epk|b[\\s._-]*roll)\\b|" +
        "pencil[\\s._-]*test|shot[\\s._-]*demo|transformation|test[\\s._-]*footage|" +
        "deleted[\\s._-]*scenes?|behind[\\s._-]*the[\\s._-]*scenes|making[\\s._-]*of|" +
        "a[\\s._-]*look[\\s._-]*back|charlie[\\s._-]*rose|gag[\\s._-]*reel|scorsese[\\s._-]*on[\\s._-]*scorsese|" +
        "crossing[\\s._-]*criminal|stills[\\s._-]*with[\\s._-]*score)"
)

private val AV1_CODEC_FILE_REGEX = Regex("(?i)(?:^|[\\s._(\\[-])[aA][vV]1(?:$|[\\s._)\\]-])")

private fun isAv1StreamOrName(text: String): Boolean = AV1_CODEC_FILE_REGEX.containsMatchIn(text)

private suspend fun resolveDirectArchiveCdnUrlAndSize(rawUrl: String): Pair<String, Long> =
    StreamPrewarmManager.resolveDirectCdnUrlAndSize(rawUrl)

data class SrtCue(
    val startMs: Long,
    val endMs: Long,
    val text: String
)

data class PlayerSubtitleOption(
    val fileName: String,
    val language: String,
    val downloadUrl: String,
    val isGzipped: Boolean = false,
    val fps: Float = 0f,
    val downloads: Int = 0
)

data class PlayerVersionOption(
    val label: String,
    val url: String,
    val languageRank: Int = 1,
    val sizeBytes: Long = 0L,
    val height: Int = 0,
    val width: Int = 0,
    val smoothnessScore: Long = 0L
)

private data class ParsedEpisodeContext(
    val isSeries: Boolean,
    val seriesTitle: String,
    val season: Int,
    val episode: Int,
    val episodeTitle: String
)

object PlaybackProgressStore {
    private const val PREFS_NAME = "mediastudio_playback_progress"
    private const val MIN_SAVE_MS = 45_000L

    private fun normalizeKey(rawKey: String, profileId: String = "p1"): String {
        val clean = rawKey.trim()
        if (clean.isBlank()) return ""
        val p = profileId.trim().ifBlank { "p1" }.replace(Regex("[^a-zA-Z0-9_-]"), "")
        return "prog_${p}_" + clean.replace(Regex("[^a-zA-Z0-9._-]"), "_").take(130)
    }

    fun getSavedPositionMs(context: Context, key: String): Long {
        val activeId = com.example.mediastudio.data.profile.ProfileStore.getActiveProfileId(context)
        val k = normalizeKey(key, activeId)
        if (k.isBlank()) return 0L
        return try {
            val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            prefs.getLong(k, 0L)
        } catch (_: Exception) {
            0L
        }
    }

    fun saveProgress(context: Context, key: String, positionMs: Long, durationMs: Long) {
        val activeId = com.example.mediastudio.data.profile.ProfileStore.getActiveProfileId(context)
        val k = normalizeKey(key, activeId)
        if (k.isBlank()) return
        try {
            val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            if (durationMs > 120_000L && positionMs >= (durationMs * 0.95).toLong()) {
                prefs.edit().remove(k).apply()
            } else if (positionMs >= MIN_SAVE_MS) {
                prefs.edit().putLong(k, positionMs).apply()
            }
        } catch (_: Exception) {
        }
    }

    fun clearProgress(context: Context, key: String) {
        val activeId = com.example.mediastudio.data.profile.ProfileStore.getActiveProfileId(context)
        val k = normalizeKey(key, activeId)
        if (k.isBlank()) return
        try {
            val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            prefs.edit().remove(k).apply()
        } catch (_: Exception) {
        }
    }

    data class SeriesResumeState(
        val seasonNumber: Int,
        val episodeNumber: Int,
        val positionMs: Long,
        val fileUrl: String
    )

    fun saveSeriesEpisodeProgress(
        context: Context,
        seriesIdentifier: String,
        seasonNumber: Int,
        episodeNumber: Int,
        fileUrl: String,
        positionMs: Long,
        durationMs: Long,
        allowZeroStart: Boolean = false
    ) {
        val baseKey = normalizeKey("series_last_$seriesIdentifier", com.example.mediastudio.data.profile.ProfileStore.getActiveProfileId(context))
        if (baseKey.isBlank()) return
        try {
            val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            if (!allowZeroStart && durationMs > 120_000L && positionMs >= (durationMs * 0.95).toLong()) {
                prefs.edit().remove(baseKey).apply()
            } else if (allowZeroStart || positionMs >= MIN_SAVE_MS) {
                val safePos = positionMs.coerceAtLeast(0L)
                val payload = "$seasonNumber|$episodeNumber|$safePos|$fileUrl"
                prefs.edit().putString(baseKey, payload).apply()
            }
        } catch (_: Exception) {
        }
    }

    fun getSeriesEpisodeProgress(context: Context, seriesIdentifier: String): SeriesResumeState? {
        val baseKey = normalizeKey("series_last_$seriesIdentifier", com.example.mediastudio.data.profile.ProfileStore.getActiveProfileId(context))
        if (baseKey.isBlank()) return null
        return try {
            val raw = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                .getString(baseKey, null) ?: return null
            val parts = raw.split("|", limit = 4)
            if (parts.size < 4) return null
            val s = parts[0].toIntOrNull() ?: return null
            val e = parts[1].toIntOrNull() ?: return null
            val pos = parts[2].toLongOrNull() ?: return null
            val url = parts[3]
            if (pos < 0L) null else SeriesResumeState(s, e, pos, url)
        } catch (_: Exception) {
            null
        }
    }

    fun formatShort(ms: Long): String {
        if (ms <= 0L) return ""
        val totalSec = ms / 1000L
        val h = totalSec / 3600L
        val m = (totalSec % 3600L) / 60L
        val s = totalSec % 60L
        return if (h > 0L) String.format(Locale.US, "%d:%02d:%02d", h, m, s)
        else String.format(Locale.US, "%02d:%02d", m, s)
    }
}

@OptIn(UnstableApi::class)
@Composable
fun PlayerScreen(
    identifier: String,
    movieTitle: String,
    movieYear: String = "",
    directVideoUrl: String = "",
    seriesEpisodes: List<com.example.mediastudio.data.api.SeriesEpisode> = emptyList(),
    currentEpisodeIndex: Int = -1,
    onSelectEpisodeIndex: ((Int) -> Unit)? = null,
    onNavigateBack: () -> Unit
) {
    val context = LocalContext.current
    val coroutineScope = rememberCoroutineScope()
    val fallbackVideoUrl = "https://archive.org/download/$identifier/$identifier.mp4"

    var isPlaying by remember { mutableStateOf(true) }
    var isBuffering by remember { mutableStateOf(true) }
    var currentPosition by remember { mutableLongStateOf(0L) }
    var duration by remember { mutableLongStateOf(0L) }
    var showControls by remember { mutableStateOf(false) }
    var controlsInteractionTick by remember { mutableIntStateOf(0) }

    var videoResizeMode by remember { mutableIntStateOf(AspectRatioFrameLayout.RESIZE_MODE_FIT) }
    var detectedVideoFps by remember { mutableFloatStateOf(0f) }
    var detectedWidth by remember { mutableIntStateOf(0) }
    var detectedHeight by remember { mutableIntStateOf(0) }
    var detectedSizeBytes by remember { mutableLongStateOf(0L) }
    var resolvedMovieYear by remember { mutableStateOf(movieYear) }
    var resolvedMediaType by remember { mutableStateOf<String?>(null) }

    var activeStreamUrl by remember { mutableStateOf("") }
    var streamAttemptToken by remember { mutableIntStateOf(0) }
    var triedAlternativeUrls by remember { mutableStateOf<Set<String>>(emptySet()) }
    var fallbackAttemptsUsed by remember { mutableIntStateOf(0) }
    var exhaustedAllFallbacks by remember { mutableStateOf(false) }
    var midStreamRetryCount by remember { mutableIntStateOf(0) }
    var playbackErrorMessage by remember { mutableStateOf("") }
    var stallCountForCurrentStream by remember { mutableIntStateOf(0) }
    var userLockedVersion by remember { mutableStateOf(false) }
    var showSwitchVersionPrompt by remember { mutableStateOf(false) }
    var switchPromptDismissedForUrl by remember { mutableStateOf("") }

    var quickHudMessage by remember { mutableStateOf("") }
    var quickHudTick by remember { mutableIntStateOf(0) }
    var isContinuousSeeking by remember { mutableStateOf(false) }

    var availableVersions by remember { mutableStateOf<List<PlayerVersionOption>>(emptyList()) }
    var selectedVersion by remember { mutableStateOf<PlayerVersionOption?>(null) }
    var showQualityDialog by remember { mutableStateOf(false) }

    var showSubtitleDialog by remember { mutableStateOf(false) }
    var subtitleList by remember { mutableStateOf<List<PlayerSubtitleOption>>(emptyList()) }
    var isLoadingSubtitles by remember { mutableStateOf(false) }
    var isTranslatingSubtitles by remember { mutableStateOf(false) }
    var activeSubtitleName by remember { mutableStateOf<String?>(null) }
    var activeSubtitleFps by remember { mutableFloatStateOf(0f) }
    var rawActiveCues by remember { mutableStateOf<List<SrtCue>>(emptyList()) }
    var parsedCues by remember { mutableStateOf<List<SrtCue>>(emptyList()) }
    var manualFpsRatio by remember { mutableFloatStateOf(1.0f) }
    var manualFpsLabel by remember { mutableStateOf("") }
    var showFpsDialog by remember { mutableStateOf(false) }
    var appliedFpsConversionLabel by remember { mutableStateOf("") }
    var lastNotifiedFpsKey by remember { mutableStateOf("") }
    var currentSubtitleText by remember { mutableStateOf("") }
    var subtitleOffsetMs by remember { mutableLongStateOf(0L) }
    var cachedAutoTranslatedCues by remember { mutableStateOf<List<SrtCue>>(emptyList()) }

    var showAudioDialog by remember { mutableStateOf(false) }
    var hasMultipleAudioTracks by remember { mutableStateOf(false) }
    var hasNotifiedMultiAudio by remember { mutableStateOf(false) }

    val isActualSeriesPlayback = resolvedMediaType == "series" ||
        identifier.startsWith("tmdb-tv-") ||
        (currentEpisodeIndex in seriesEpisodes.indices &&
            seriesEpisodes[currentEpisodeIndex].fileUrl.isNotBlank() &&
            seriesEpisodes[currentEpisodeIndex].fileUrl == directVideoUrl)

    val nextEpisode = if (isActualSeriesPlayback && currentEpisodeIndex >= 0 && currentEpisodeIndex + 1 < seriesEpisodes.size) {
        seriesEpisodes[currentEpisodeIndex + 1]
    } else {
        null
    }
    val latestMovieTitle by rememberUpdatedState(movieTitle)
    val latestDirectVideoUrl by rememberUpdatedState(directVideoUrl)
    val latestActiveStreamUrl by rememberUpdatedState(activeStreamUrl)
    val latestResolvedMediaType by rememberUpdatedState(resolvedMediaType)
    val latestCurrentEpisodeIndex by rememberUpdatedState(currentEpisodeIndex)
    val latestSeriesEpisodes by rememberUpdatedState(seriesEpisodes)
    val latestNextEpisode by rememberUpdatedState(nextEpisode)
    var nextEpisodeDismissed by remember(identifier, directVideoUrl, currentEpisodeIndex) { mutableStateOf(false) }
    var nextEpisodeAutoLaunched by remember(identifier, directVideoUrl, currentEpisodeIndex) { mutableStateOf(false) }
    var nextEpisodeCountdownSec by remember(identifier, directVideoUrl, currentEpisodeIndex) { mutableIntStateOf(12) }
    val isInOutroWindow = nextEpisode != null &&
        !nextEpisodeDismissed &&
        onSelectEpisodeIndex != null &&
        duration > 180_000L &&
        (duration - currentPosition) in 1L..40_000L

    val rootFocusRequester = remember { FocusRequester() }
    val centerPauseFocusRequester = remember { FocusRequester() }

    var pendingPreSeekMs by remember { mutableLongStateOf(0L) }
    var streamOpenedAtMs by remember { mutableLongStateOf(0L) }

    val exoPlayer = remember {
        // V60 Netflix/Max profil prilagođen za Archive.org + Fire TV Stick (brz start 1.5s, 64 MB RAM strop)
        val loadControl = DefaultLoadControl.Builder()
            .setAllocator(DefaultAllocator(true, 256 * 1024))
            .setBufferDurationsMs(
                15_000, // minBufferMs: 15s unaprijed
                75_000, // maxBufferMs: 75s drip-feed strop
                1_500,  // bufferForPlaybackMs: brzi start (1.5s)
                4_500   // bufferForPlaybackAfterRebufferMs: brz ali stabilan nastavak nakon zastoja
            )
            .setTargetBufferBytes(64 * 1024 * 1024)
            .setBackBuffer(10_000, true)
            .setPrioritizeTimeOverSizeThresholds(true)
            .build()

        val cacheDataSourceFactory = StreamPrewarmManager.buildPlaybackCacheDataSourceFactory(context)

        val renderersFactory = DefaultRenderersFactory(context)
            .setExtensionRendererMode(DefaultRenderersFactory.EXTENSION_RENDERER_MODE_ON)
            .setEnableDecoderFallback(true)

        val audioAttributes = AudioAttributes.Builder()
            .setUsage(C.USAGE_MEDIA)
            .setContentType(C.AUDIO_CONTENT_TYPE_MOVIE)
            .build()

        val player = ExoPlayer.Builder(context, renderersFactory)
            .setLoadControl(loadControl)
            .setMediaSourceFactory(
                DefaultMediaSourceFactory(cacheDataSourceFactory)
                    .setLoadErrorHandlingPolicy(DefaultLoadErrorHandlingPolicy(6))
            )
            .build()

        player.setAudioAttributes(audioAttributes, true)

        player.trackSelectionParameters = player.trackSelectionParameters
            .buildUpon()
            .setPreferredAudioLanguages("hr", "hrv", "en", "eng")
            .build()

        player
    }

    fun startStreamDirect(remoteUrl: String, startPositionMs: Long) {
        coroutineScope.launch {
            try {
                streamOpenedAtMs = System.currentTimeMillis()
                val (resolvedCdnUrl, headSizeBytes) = resolveDirectArchiveCdnUrlAndSize(remoteUrl)
                if (headSizeBytes > 0L && detectedSizeBytes <= 0L) {
                    detectedSizeBytes = headSizeBytes
                }
                if (startPositionMs > 1_500L) {
                    // Cisti pre-seek prije starta: ne skida 0:00 nego odmah salje HTTP Range na spremljenu poziciju
                    pendingPreSeekMs = startPositionMs
                    exoPlayer.playWhenReady = false
                    exoPlayer.setMediaItem(MediaItem.fromUri(resolvedCdnUrl))
                    exoPlayer.prepare()
                    exoPlayer.seekTo(startPositionMs)
                } else {
                    pendingPreSeekMs = 0L
                    exoPlayer.setMediaItem(MediaItem.fromUri(resolvedCdnUrl), 0L)
                    exoPlayer.prepare()
                    exoPlayer.playWhenReady = true
                }
            } catch (_: Exception) {
            }
        }
    }

    fun switchToFallbackStream(reasonLabel: String) {
        if (exhaustedAllFallbacks || fallbackAttemptsUsed >= 6) {
            isBuffering = false
            if (duration <= 0L) {
                playbackErrorMessage = "Učitavanje traje dulje nego uobičajeno (privremeno zagušenje Archive.org servera). Pokušajte ponovno za trenutak."
            }
            return
        }
        val resumePos = exoPlayer.currentPosition.coerceAtLeast(0L)
        fallbackAttemptsUsed++
        isBuffering = true
        playbackErrorMessage = ""
        coroutineScope.launch {
            var pool = availableVersions
            if (pool.size <= 1) {
                val cleanId = extractArchiveItemId(identifier, activeStreamUrl.ifBlank { directVideoUrl })
                val sbItem = resolveSupabaseItemForPlayback(identifier, activeStreamUrl.ifBlank { directVideoUrl })
                val epCtx = parseEpisodeContext(identifier, movieTitle, activeStreamUrl.ifBlank { directVideoUrl }, sbItem?.mediaType)
                val discovered = loadAllMovieVersions(
                    cleanArchiveId = cleanId,
                    currentUrl = activeStreamUrl,
                    movieTitle = movieTitle,
                    movieYear = resolvedMovieYear,
                    expectedRuntimeMins = sbItem?.tmdbRuntime ?: 0,
                    episodeCtx = epCtx,
                    searchAlternativeItems = !isConcertTitleOrId(identifier, movieTitle),
                    sbItem = sbItem
                )
                if (discovered.isNotEmpty()) {
                    pool = discovered
                    availableVersions = discovered
                }
            }

            val isCodecOrAudioFallback = reasonLabel.contains("kodek", ignoreCase = true) ||
                reasonLabel.contains("audio", ignoreCase = true)

            val compatibleCandidates = if (isCodecOrAudioFallback) {
                pool.filter { opt ->
                    !urlsMatchArchiveFile(opt.url, activeStreamUrl) &&
                        opt.url !in triedAlternativeUrls &&
                        !isAv1StreamOrName("${opt.label} ${opt.url}")
                }
            } else {
                emptyList()
            }

            val compatibleMp4Candidates = compatibleCandidates.filter { opt ->
                opt.url.substringBefore("?").endsWith(".mp4", ignoreCase = true)
            }

            val lighterCandidates = if (reasonLabel.contains("Zastoj", ignoreCase = true)) {
                pool.filter { opt ->
                    !urlsMatchArchiveFile(opt.url, activeStreamUrl) &&
                        opt.url !in triedAlternativeUrls &&
                        !isAv1StreamOrName("${opt.label} ${opt.url}") &&
                        (opt.sizeBytes in 1L..1_600_000_000L || opt.height in 480..720 || opt.url.contains(".ia.mp4", true))
                }
            } else {
                emptyList()
            }

            if (reasonLabel.contains("Zastoj", ignoreCase = true) && (userLockedVersion || lighterCandidates.isEmpty())) {
                fallbackAttemptsUsed--
                quickHudMessage = "⏳ Puni se međuspremnik (4K / velika datoteka)..."
                quickHudTick++
                return@launch
            }

            val existingSbItem = resolveSupabaseItemForPlayback(identifier, activeStreamUrl.ifBlank { directVideoUrl })
            val candidate = compatibleMp4Candidates.firstOrNull()?.url
                ?: compatibleCandidates.firstOrNull()?.url
                ?: lighterCandidates.firstOrNull()?.url
                ?: pool.firstOrNull { opt ->
                    !urlsMatchArchiveFile(opt.url, activeStreamUrl) && opt.url !in triedAlternativeUrls
                }?.url
                ?: if (existingSbItem == null || existingSbItem.tmdbId <= 0) {
                    findCompatibleMp4Fallback(activeStreamUrl, movieTitle, triedAlternativeUrls + activeStreamUrl)
                } else {
                    null
                }

            if (!candidate.isNullOrBlank() && !urlsMatchArchiveFile(candidate, activeStreamUrl) && candidate !in triedAlternativeUrls) {
                val chosenOpt = pool.find { urlsMatchArchiveFile(it.url, candidate) }
                triedAlternativeUrls = triedAlternativeUrls + activeStreamUrl + candidate
                activeStreamUrl = candidate
                selectedVersion = chosenOpt
                detectedSizeBytes = chosenOpt?.sizeBytes ?: 0L
                detectedHeight = chosenOpt?.height ?: 0
                detectedWidth = chosenOpt?.width ?: 0
                detectedVideoFps = 0f
                midStreamRetryCount = 0
                stallCountForCurrentStream = 0
                streamAttemptToken++
                startStreamDirect(candidate, resumePos)
                quickHudMessage = if (isCodecOrAudioFallback) {
                    "🎬 $reasonLabel — prebačeno na kompatibilnu kopiju"
                } else {
                    "⚡ $reasonLabel — prebačeno na lakšu/bržu kopiju"
                }
                quickHudTick++
            } else {
                exhaustedAllFallbacks = true
                if (reasonLabel.contains("video kodek", ignoreCase = true)) {
                    isBuffering = false
                    playbackErrorMessage = "Video kodek (AV1/HEVC) nije podržan na ovom uređaju, a kompatibilna MP4 verzija još nije dostupna."
                } else if (duration <= 0L && exoPlayer.playbackState == Player.STATE_IDLE) {
                    isBuffering = false
                    playbackErrorMessage = "Učitavanje traje dulje nego uobičajeno (privremeno zagušenje Archive.org servera). Pokušajte ponovno za trenutak."
                } else if (duration <= 0L) {
                    // Jedini izvor se još uvijek spaja na Archive.org CDN — ne prekidaj ga lažnom greškom
                    quickHudMessage = "⏳ Sporiji odziv Archive.org servera, pričekajte učitavanje..."
                    quickHudTick++
                }
            }
        }
    }

    LaunchedEffect(activeStreamUrl, streamAttemptToken) {
        if (activeStreamUrl.isBlank()) return@LaunchedEffect
        delay(12_000L)
        if (duration <= 0L && exoPlayer.playWhenReady && !exhaustedAllFallbacks) {
            switchToFallbackStream("Sporo pokretanje")
        }
        delay(45_000L)
        if (duration <= 0L && !exoPlayer.isPlaying && exoPlayer.playbackState == Player.STATE_IDLE && playbackErrorMessage.isEmpty()) {
            isBuffering = false
            playbackErrorMessage = "Učitavanje traje dulje nego uobičajeno (privremeno zagušenje Archive.org servera). Pokušajte ponovno za trenutak."
        }
    }

    LaunchedEffect(isBuffering, isPlaying, activeStreamUrl, streamAttemptToken) {
        if (isBuffering && isPlaying && duration > 0L && activeStreamUrl.isNotBlank() && !exhaustedAllFallbacks) {
            delay(7_500L)
            if (isBuffering && isPlaying && !exhaustedAllFallbacks) {
                stallCountForCurrentStream++
                val hasOtherVersion = availableVersions.any { opt ->
                    !urlsMatchArchiveFile(opt.url, activeStreamUrl) &&
                        opt.url !in triedAlternativeUrls &&
                        !isAv1StreamOrName("${opt.label} ${opt.url}")
                }
                if (hasOtherVersion && !userLockedVersion && switchPromptDismissedForUrl != activeStreamUrl) {
                    showSwitchVersionPrompt = true
                } else if (stallCountForCurrentStream == 1) {
                    val szNote = if (detectedSizeBytes > 0L) " (${formatFileSizeHuman(detectedSizeBytes)})" else ""
                    quickHudMessage = "⏳ Punjenje spremnika$szNote..."
                    quickHudTick++
                }
            }
        }
    }

    LaunchedEffect(rawActiveCues, manualFpsRatio, manualFpsLabel) {
        if (rawActiveCues.isEmpty()) {
            parsedCues = emptyList()
            appliedFpsConversionLabel = ""
            return@LaunchedEffect
        }
        val (converted, convLabel) = applyManualSubtitleFpsRatio(
            cues = rawActiveCues,
            ratio = manualFpsRatio,
            label = manualFpsLabel
        )
        parsedCues = converted
        appliedFpsConversionLabel = convLabel
    }

    LaunchedEffect(rawActiveCues, duration, activeSubtitleName, manualFpsLabel) {
        if (rawActiveCues.size < 40 || duration < 1_800_000L || activeSubtitleName == null || manualFpsLabel.isNotEmpty()) {
            return@LaunchedEffect
        }
        val lastCueEndMs = rawActiveCues.maxOfOrNull { it.endMs } ?: return@LaunchedEffect
        if (lastCueEndMs <= 0L) return@LaunchedEffect
        val ratio = lastCueEndMs.toDouble() / duration.toDouble()
        val key = "${activeSubtitleName}_${duration / 60_000L}"
        if (key == lastNotifiedFpsKey) return@LaunchedEffect
        when {
            ratio in 1.035..1.052 -> {
                lastNotifiedFpsKey = key
                quickHudMessage = "🎞️ Moguć nesklad 25→23.976 fps (CC → Brzina titla)"
                quickHudTick++
            }
            ratio in 0.948..0.965 -> {
                lastNotifiedFpsKey = key
                quickHudMessage = "🎞️ Moguć nesklad 23.976→25 fps (CC → Brzina titla)"
                quickHudTick++
            }
        }
    }

    BackHandler {
        when {
            showSwitchVersionPrompt -> {
                showSwitchVersionPrompt = false
                switchPromptDismissedForUrl = activeStreamUrl
            }
            showQualityDialog -> showQualityDialog = false
            showFpsDialog -> showFpsDialog = false
            showSubtitleDialog -> showSubtitleDialog = false
            showAudioDialog -> showAudioDialog = false
            showControls -> {
                showControls = false
                try {
                    rootFocusRequester.requestFocus()
                } catch (_: Exception) {}
            }
            exoPlayer.isPlaying -> {
                exoPlayer.pause()
                isPlaying = false
                quickHudMessage = "⏸ Pauzirano (pritisni Back ponovno za izlaz)"
                quickHudTick++
            }
            else -> {
                exoPlayer.stop()
                onNavigateBack()
            }
        }
    }

    LaunchedEffect(identifier, directVideoUrl) {
        videoResizeMode = AspectRatioFrameLayout.RESIZE_MODE_FIT
        detectedVideoFps = 0f
        detectedWidth = 0
        detectedHeight = 0
        detectedSizeBytes = 0L
        hasMultipleAudioTracks = false
        hasNotifiedMultiAudio = false
        triedAlternativeUrls = emptySet()
        fallbackAttemptsUsed = 0
        exhaustedAllFallbacks = false
        midStreamRetryCount = 0
        stallCountForCurrentStream = 0
        userLockedVersion = false
        showSwitchVersionPrompt = false
        switchPromptDismissedForUrl = ""
        playbackErrorMessage = ""
        isBuffering = true

        availableVersions = emptyList()
        selectedVersion = null

        activeSubtitleName = null
        activeSubtitleFps = 0f
        manualFpsRatio = 1.0f
        manualFpsLabel = ""
        rawActiveCues = emptyList()
        parsedCues = emptyList()
        appliedFpsConversionLabel = ""
        lastNotifiedFpsKey = ""
        currentSubtitleText = ""
        subtitleOffsetMs = 0L
        subtitleList = emptyList()
        cachedAutoTranslatedCues = emptyList()
        isTranslatingSubtitles = false

        val cleanArchiveId = extractArchiveItemId(identifier, directVideoUrl)
        val subtitleDbKey = buildSubtitleDbKey(identifier, directVideoUrl)
        val progressKey = subtitleDbKey.ifBlank { identifier }
        val safeCacheSlug = subtitleDbKey.replace(Regex("[^a-zA-Z0-9._-]"), "_").take(90)
        val localCacheFile = File(context.cacheDir, "sub_hr_v5_$safeCacheSlug.json")

        val sbMeta = resolveSupabaseItemForPlayback(identifier, directVideoUrl)
        resolvedMediaType = sbMeta?.mediaType
        val titleEmbeddedYear = Regex("\\(\\s*(19\\d{2}|20\\d{2})\\s*\\)").find(movieTitle)?.groupValues?.get(1).orEmpty()
        val effectiveYear = movieYear.ifBlank {
            sbMeta?.releaseYear?.takeIf { it > 0 }?.toString() ?: titleEmbeddedYear
        }
        resolvedMovieYear = effectiveYear

        val initialUrl = if (directVideoUrl.isNotEmpty()) {
            directVideoUrl
        } else {
            val initTargetWords = normalizeTitleWordsForMatch(cleanMovieTitleForSubtitleSearch(movieTitle))
            val initTargetYear = effectiveYear.toIntOrNull() ?: 0
            val initSeqSig = extractSequelSignature(movieTitle)
            val initIsMulti = identifier.contains(",f", ignoreCase = true) ||
                identifier.contains(",tmdb-", ignoreCase = true) ||
                Regex("(?i)\\b(filmography|complete\\s+films|collection|anthology|trilogy|quadrilogy|pack|boxset|box\\s*set|cartoons|shorts|volumes|films\\s+culte|erotica)\\b")
                    .containsMatchIn("$cleanArchiveId $movieTitle")
            val moduleQualities = ArchiveMetadataModule.fetchAvailableQualities(cleanArchiveId)
                .filterNot { UNWANTED_CLIP_REGEX.containsMatchIn("${it.label} ${it.url}") }
                .filter { q ->
                    !initIsMulti || isCompatibleSameMovieFile(
                        candidateFilename = q.url,
                        targetYear = initTargetYear,
                        targetSequelSig = initSeqSig,
                        targetTitleWords = initTargetWords,
                        currentFileStemTitle = cleanMovieTitleForSubtitleSearch(movieTitle),
                        strictTitleCheck = true
                    )
                }
            val mapped = moduleQualities.map {
                PlayerVersionOption(
                    label = it.label,
                    url = it.url,
                    languageRank = classifyVersionLanguageRank("${it.label} ${it.url}"),
                    sizeBytes = it.sizeBytes,
                    height = it.height,
                    smoothnessScore = scoreVersionSmoothness("${it.label} ${it.url}", it.height, it.sizeBytes, it.url.contains(".ia.mp4", true))
                )
            }.sortedWith(
                compareBy<PlayerVersionOption> { it.languageRank }
                    .thenByDescending { it.smoothnessScore }
            )
            availableVersions = mapped
            val bestQuality = mapped.firstOrNull()
            selectedVersion = bestQuality
            detectedSizeBytes = bestQuality?.sizeBytes ?: 0L
            detectedHeight = bestQuality?.height ?: 0
            bestQuality?.url ?: fallbackVideoUrl
        }

        activeStreamUrl = initialUrl
        streamAttemptToken++
        val savedResumeMs = PlaybackProgressStore.getSavedPositionMs(context, progressKey)
        startStreamDirect(initialUrl, savedResumeMs)
        if (savedResumeMs >= 45_000L) {
            quickHudMessage = "▶ Nastavljeno od ${PlaybackProgressStore.formatShort(savedResumeMs)}"
            quickHudTick++
        }

        launch {
            while (duration <= 0L) {
                delay(500L)
            }
            delay(1500L)
            val concertMode = isConcertTitleOrId(identifier, movieTitle)
            val resolvedSbItem = resolveSupabaseItemForPlayback(identifier, activeStreamUrl.ifBlank { directVideoUrl })
            val episodeCtx = parseEpisodeContext(identifier, movieTitle, directVideoUrl, resolvedSbItem?.mediaType)
            val expectedRuntimeMins = resolvedSbItem?.tmdbRuntime?.takeIf { it > 0 } ?: 0

            val discoveredVersions = loadAllMovieVersions(
                cleanArchiveId = cleanArchiveId,
                currentUrl = activeStreamUrl,
                movieTitle = movieTitle,
                movieYear = effectiveYear,
                expectedRuntimeMins = expectedRuntimeMins,
                episodeCtx = episodeCtx,
                searchAlternativeItems = !concertMode,
                sbItem = resolvedSbItem
            )

            if (discoveredVersions.isNotEmpty()) {
                availableVersions = discoveredVersions
                val currentMatched = discoveredVersions.find {
                    urlsMatchArchiveFile(it.url, activeStreamUrl)
                }
                if (currentMatched != null) {
                    if (detectedSizeBytes <= 0L && currentMatched.sizeBytes > 0L) detectedSizeBytes = currentMatched.sizeBytes
                    if (detectedHeight <= 0 && currentMatched.height > 0) detectedHeight = currentMatched.height
                    if (detectedWidth <= 0 && currentMatched.width > 0) detectedWidth = currentMatched.width
                }
                val bestOption = discoveredVersions.first()
                val currentRank = currentMatched?.languageRank ?: classifyVersionLanguageRank("$cleanArchiveId $activeStreamUrl")
                val currentIsAv1 = isAv1StreamOrName(activeStreamUrl) && !isAv1StreamOrName(bestOption.url)
                val effectiveCurrentSize = (currentMatched?.sizeBytes ?: 0L).takeIf { it > 0L } ?: detectedSizeBytes
                val currentIsHeavy = effectiveCurrentSize > 1_650_000_000L &&
                    bestOption.sizeBytes in 250_000_000L..1_550_000_000L &&
                    bestOption.height >= 720

                if (!userLockedVersion && !urlsMatchArchiveFile(bestOption.url, activeStreamUrl) &&
                    (currentIsAv1 || (currentRank >= 2 && bestOption.languageRank < currentRank) || currentIsHeavy)
                ) {
                    val resumePos = exoPlayer.currentPosition.coerceAtLeast(0L)
                    selectedVersion = bestOption
                    activeStreamUrl = bestOption.url
                    detectedSizeBytes = bestOption.sizeBytes
                    detectedHeight = bestOption.height
                    detectedWidth = bestOption.width
                    detectedVideoFps = 0f
                    midStreamRetryCount = 0
                    stallCountForCurrentStream = 0
                    streamAttemptToken++
                    startStreamDirect(bestOption.url, resumePos)
                    quickHudMessage = when {
                        currentIsAv1 -> "🎬 Odabrana kompatibilna verzija (AV1 ostaje pod ⚙ Verzije)"
                        currentIsHeavy -> "⚡ Odabrana glatka verzija (${formatFileSizeHuman(bestOption.sizeBytes)})"
                        else -> "🔊 Odabrana originalna verzija (ostale u ⚙ Verzije)"
                    }
                    quickHudTick++
                } else {
                    selectedVersion = currentMatched ?: bestOption
                }
            }
        }

        launch {
            // Čekaj da film stvarno krene s reprodukcijom (duration > 0) kako titlovi ne bi gušili inicijalno učitavanje videa
            while (duration <= 0L) {
                delay(400L)
            }
            val concertMode = isConcertTitleOrId(identifier, movieTitle)
            if (concertMode) {
                val archiveOnlySubs = searchAllSubtitles(
                    rawIdentifier = identifier,
                    archiveItemId = cleanArchiveId,
                    movieTitle = movieTitle,
                    movieYear = effectiveYear,
                    directVideoUrl = activeStreamUrl.ifBlank { directVideoUrl },
                    mediaTypeHint = sbMeta?.mediaType,
                    tmdbIdHint = sbMeta?.tmdbId ?: 0,
                    archiveOnly = true
                )
                subtitleList = archiveOnlySubs
                if (archiveOnlySubs.isNotEmpty()) {
                    val bestSub = archiveOnlySubs.first()
                    val rawSrt = downloadSubtitleText(bestSub)
                    val initialCues = parseSrtContent(rawSrt)
                    if (initialCues.isNotEmpty()) {
                        activeSubtitleName = bestSub.fileName
                        activeSubtitleFps = bestSub.fps
                        rawActiveCues = initialCues
                        quickHudMessage = "💬 Titlovi: [Archive] ${bestSub.fileName}"
                        quickHudTick++
                    }
                }
                return@launch
            }

            val localCached = readCachedTranslatedCues(localCacheFile)
            if (localCached != null && localCached.first.isNotEmpty()) {
                val (cachedCues, cachedFps) = localCached
                val dbOptionName = "🇭🇷 Baza titlova ($movieTitle)"
                val dbOption = PlayerSubtitleOption(
                    fileName = dbOptionName,
                    language = "HR-DB",
                    downloadUrl = "cached://$safeCacheSlug",
                    fps = cachedFps
                )
                cachedAutoTranslatedCues = cachedCues
                activeSubtitleName = dbOptionName
                activeSubtitleFps = cachedFps
                rawActiveCues = cachedCues
                subtitleList = listOf(dbOption)
                quickHudMessage = "💬 Titlovi učitani iz predmemorije"
                quickHudTick++

                launch {
                    if (fetchSubtitleFromSupabase(subtitleDbKey) == null) {
                        saveSubtitleToSupabase(subtitleDbKey, movieTitle, cachedCues)
                    }
                }

                val extraSubs = searchAllSubtitles(
                    rawIdentifier = identifier,
                    archiveItemId = cleanArchiveId,
                    movieTitle = movieTitle,
                    movieYear = effectiveYear,
                    directVideoUrl = activeStreamUrl.ifBlank { directVideoUrl },
                    mediaTypeHint = sbMeta?.mediaType,
                    tmdbIdHint = sbMeta?.tmdbId ?: 0
                )
                subtitleList = listOf(dbOption) + extraSubs
                return@launch
            }

            val cloudSub = fetchSubtitleFromSupabase(subtitleDbKey)
            if (cloudSub != null && cloudSub.second.isNotEmpty()) {
                val (sourceName, dbCues) = cloudSub
                val dbFps = extractFpsFromText(sourceName)
                writeCachedTranslatedCues(localCacheFile, dbCues, dbFps)
                val cleanDisplaySource = sourceName.replace(Regex("\\s*\\[\\d+(?:\\.\\d+)?fps\\]"), "").trim()
                val dbOptionName = "🇭🇷 Baza titlova ($cleanDisplaySource)"
                val dbOption = PlayerSubtitleOption(
                    fileName = dbOptionName,
                    language = "HR-DB",
                    downloadUrl = "cached://$safeCacheSlug",
                    fps = dbFps
                )
                cachedAutoTranslatedCues = dbCues
                activeSubtitleName = dbOptionName
                activeSubtitleFps = dbFps
                rawActiveCues = dbCues
                subtitleList = listOf(dbOption)
                quickHudMessage = "💬 Titlovi učitani iz baze"
                quickHudTick++

                val extraSubs = searchAllSubtitles(
                    rawIdentifier = identifier,
                    archiveItemId = cleanArchiveId,
                    movieTitle = movieTitle,
                    movieYear = effectiveYear,
                    directVideoUrl = activeStreamUrl.ifBlank { directVideoUrl },
                    mediaTypeHint = sbMeta?.mediaType,
                    tmdbIdHint = sbMeta?.tmdbId ?: 0
                )
                subtitleList = listOf(dbOption) + extraSubs
                return@launch
            }

            isLoadingSubtitles = true
            val foundSubs = searchAllSubtitles(
                rawIdentifier = identifier,
                archiveItemId = cleanArchiveId,
                movieTitle = movieTitle,
                movieYear = effectiveYear,
                directVideoUrl = activeStreamUrl.ifBlank { directVideoUrl },
                mediaTypeHint = sbMeta?.mediaType,
                tmdbIdHint = sbMeta?.tmdbId ?: 0
            )
            isLoadingSubtitles = false

            if (foundSubs.isEmpty()) {
                subtitleList = emptyList()
                quickHudMessage = "💬 Nema pronađenih titlova"
                quickHudTick++
                return@launch
            }

            val orderedCandidates = foundSubs.sortedWith(
                compareBy<PlayerSubtitleOption> {
                    val l = it.language.uppercase()
                    val fn = it.fileName.lowercase()
                    when {
                        l == "HRV" || l == "HR" || Regex("(?i)\\b(hr|hrv|cro|croatian)\\b").containsMatchIn(fn) -> 0
                        l == "SRP" || l == "BOS" || l == "SR" || l == "BS" || Regex("(?i)\\b(sr|srp|serbian|bos|bosnian)\\b").containsMatchIn(fn) -> 1
                        l == "ARCHIVE" -> 2
                        l == "ENG" || l == "EN" -> 3
                        else -> 4
                    }
                }.thenBy {
                    val fn = it.fileName.lowercase()
                    if (fn.endsWith(".srt") || fn.endsWith(".vtt")) 0 else 1
                }.thenByDescending { it.downloads }
            )
            var bestSub = pickBestSubtitleOption(foundSubs, detectedVideoFps)
            var initialCues = emptyList<SrtCue>()
            for (cand in orderedCandidates.take(5)) {
                val rawTxt = downloadSubtitleText(cand)
                val parsed = parseSrtContent(rawTxt, detectedVideoFps.takeIf { it > 15f } ?: cand.fps.takeIf { it > 15f } ?: 23.976f)
                if (parsed.isNotEmpty()) {
                    bestSub = cand
                    initialCues = parsed
                    break
                }
            }

            if (initialCues.isEmpty()) {
                subtitleList = foundSubs
                quickHudMessage = "💬 Nema ispravnih titlova"
                quickHudTick++
                return@launch
            }

            if (isCroatianOrRegionalSubtitle(bestSub, initialCues)) {
                subtitleList = foundSubs
                activeSubtitleName = bestSub.fileName
                activeSubtitleFps = bestSub.fps
                rawActiveCues = initialCues
                quickHudMessage = "💬 Titlovi: [${bestSub.language}] ${bestSub.fileName}"
                quickHudTick++
            } else {
                val autoOptionName = "🇭🇷 Baza titlova (${bestSub.fileName})"
                val autoOption = PlayerSubtitleOption(
                    fileName = autoOptionName,
                    language = "HR-DB",
                    downloadUrl = "cached://$safeCacheSlug",
                    fps = bestSub.fps
                )

                subtitleList = foundSubs
                activeSubtitleName = autoOptionName
                activeSubtitleFps = bestSub.fps
                rawActiveCues = initialCues
                isTranslatingSubtitles = true
                quickHudMessage = "🌐 Prevodim početak titla na hrvatski..."
                quickHudTick++

                val translatedCues = translateCuesToCroatian(
                    cues = initialCues,
                    cacheFile = localCacheFile,
                    sourceFps = bestSub.fps,
                    onFirstChunkReady = { partialHrCues ->
                        if (activeSubtitleName == autoOptionName && partialHrCues.isNotEmpty()) {
                            rawActiveCues = partialHrCues
                            quickHudMessage = "🇭🇷 Hrvatski titlovi spremni (dovršavam ostatak...)"
                            quickHudTick++
                        }
                    }
                )
                isTranslatingSubtitles = false

                if (translatedCues.isNotEmpty()) {
                    cachedAutoTranslatedCues = translatedCues
                    subtitleList = listOf(autoOption) + foundSubs
                    val savedInCloud = saveSubtitleToSupabase(subtitleDbKey, bestSub.fileName, translatedCues)

                    if (activeSubtitleName == autoOptionName) {
                        activeSubtitleName = autoOptionName
                        activeSubtitleFps = bestSub.fps
                        rawActiveCues = translatedCues
                        quickHudMessage = if (savedInCloud) {
                            "✅ Prevedeno na hrvatski i spremljeno u bazu"
                        } else {
                            "✅ Prevedeno na hrvatski"
                        }
                        quickHudTick++
                    }
                }
            }
        }
    }

    LaunchedEffect(quickHudTick) {
        if (quickHudMessage.isNotEmpty()) {
            val durationMs = when {
                quickHudMessage.startsWith("🔊") || quickHudMessage.startsWith("⚡") || quickHudMessage.startsWith("🎬") -> 4500L
                quickHudMessage.startsWith("💬") || quickHudMessage.startsWith("🌐") ||
                    quickHudMessage.startsWith("✅") || quickHudMessage.startsWith("🎞️") -> 3500L
                else -> 2000L
            }
            delay(durationMs)
            if (!isContinuousSeeking) {
                quickHudMessage = ""
            }
        }
    }

    LaunchedEffect(isInOutroWindow, nextEpisode, isPlaying) {
        if (isInOutroWindow && isPlaying && !nextEpisodeAutoLaunched) {
            nextEpisodeCountdownSec = 12
            while (nextEpisodeCountdownSec > 0 && isInOutroWindow && isPlaying && !nextEpisodeAutoLaunched) {
                delay(1000L)
                nextEpisodeCountdownSec -= 1
            }
            if (isInOutroWindow && isPlaying && !nextEpisodeAutoLaunched && onSelectEpisodeIndex != null) {
                nextEpisodeAutoLaunched = true
                onSelectEpisodeIndex(currentEpisodeIndex + 1)
            }
        }
    }

    LaunchedEffect(showControls, controlsInteractionTick, isPlaying, showSwitchVersionPrompt, showQualityDialog, showSubtitleDialog, showAudioDialog, showFpsDialog) {
        if (showControls && isPlaying && !showSwitchVersionPrompt && !showQualityDialog && !showSubtitleDialog && !showAudioDialog && !showFpsDialog) {
            delay(5000L)
            showControls = false
            try {
                rootFocusRequester.requestFocus()
            } catch (_: Exception) {
            }
        } else if (!showControls) {
            try {
                rootFocusRequester.requestFocus()
            } catch (_: Exception) {
            }
        }
    }

    DisposableEffect(Unit) {
        val activity = context as? Activity
        activity?.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
        activity?.window?.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)

        val listener = object : Player.Listener {
            override fun onIsPlayingChanged(playing: Boolean) {
                isPlaying = playing
                if (playing) {
                    playbackErrorMessage = ""
                    isBuffering = false
                }
            }

            override fun onPlaybackStateChanged(playbackState: Int) {
                isBuffering = playbackState == Player.STATE_BUFFERING
                if (playbackState == Player.STATE_READY) {
                    playbackErrorMessage = ""
                    isBuffering = false
                }
                if (playbackState == Player.STATE_ENDED) {
                    val curEndUrl = latestActiveStreamUrl.ifBlank { latestDirectVideoUrl }
                    val endKey = buildSubtitleDbKey(identifier, curEndUrl).ifBlank { identifier }
                    PlaybackProgressStore.clearProgress(context, endKey)
                    val nxtEnd = latestNextEpisode
                    if (nxtEnd != null) {
                        PlaybackProgressStore.saveSeriesEpisodeProgress(
                            context = context,
                            seriesIdentifier = identifier,
                            seasonNumber = nxtEnd.seasonNumber,
                            episodeNumber = nxtEnd.episodeNumber,
                            fileUrl = nxtEnd.fileUrl,
                            positionMs = 0L,
                            durationMs = 0L,
                            allowZeroStart = true
                        )
                    }
                    if (nxtEnd != null && !nextEpisodeDismissed && !nextEpisodeAutoLaunched && onSelectEpisodeIndex != null) {
                        nextEpisodeAutoLaunched = true
                        onSelectEpisodeIndex(latestCurrentEpisodeIndex + 1)
                    } else {
                        exoPlayer.stop()
                        onNavigateBack()
                    }
                    return
                }
                if (playbackState == Player.STATE_READY) {
                    if (pendingPreSeekMs > 0L) {
                        pendingPreSeekMs = 0L
                        exoPlayer.playWhenReady = true
                    }
                    playbackErrorMessage = ""
                    duration = exoPlayer.duration.coerceAtLeast(0L)
                    val vFmt = exoPlayer.videoFormat
                    if (vFmt != null) {
                        if (vFmt.frameRate in 15f..120f) detectedVideoFps = vFmt.frameRate
                        if (vFmt.width > 0) detectedWidth = vFmt.width
                        if (vFmt.height > 0) detectedHeight = vFmt.height
                    }
                }
            }

            override fun onPlayerError(error: PlaybackException) {
                val resumePos = exoPlayer.currentPosition.coerceAtLeast(0L)
                if (resumePos > 3_000L && midStreamRetryCount < 4 && activeStreamUrl.isNotBlank()) {
                    midStreamRetryCount++
                    isBuffering = true
                    playbackErrorMessage = ""
                    coroutineScope.launch {
                        delay(800L * midStreamRetryCount)
                        streamAttemptToken++
                        startStreamDirect(activeStreamUrl, resumePos)
                    }
                    return
                }

                if (activeStreamUrl.contains("archive.org/download/") || availableVersions.size > 1) {
                    switchToFallbackStream("Greška izvora")
                } else {
                    isBuffering = false
                    playbackErrorMessage = "Greška pri učitavanju videa (${error.errorCodeName})."
                }
            }

            override fun onTracksChanged(tracks: androidx.media3.common.Tracks) {
                val videoGroups = tracks.groups.filter { it.type == C.TRACK_TYPE_VIDEO }
                val totalVideoTracks = videoGroups.sumOf { it.length }
                var hasPlayableVideoTrack = false
                for (vg in videoGroups) {
                    for (i in 0 until vg.length) {
                        if (vg.isTrackSupported(i) && vg.isTrackSelected(i)) {
                            hasPlayableVideoTrack = true
                            val fmt = vg.getTrackFormat(i)
                            if (fmt.frameRate in 15f..120f) detectedVideoFps = fmt.frameRate
                            if (fmt.width > 0) detectedWidth = fmt.width
                            if (fmt.height > 0) detectedHeight = fmt.height
                        }
                    }
                }

                if (totalVideoTracks > 0 && !hasPlayableVideoTrack && !exhaustedAllFallbacks) {
                    switchToFallbackStream("Nepodržan video kodek (AV1/HEVC)")
                    return
                }

                val audioGroups = tracks.groups.filter { it.type == C.TRACK_TYPE_AUDIO }
                val totalAudioTracks = audioGroups.sumOf { it.length }
                hasMultipleAudioTracks = totalAudioTracks > 1

                if (totalAudioTracks > 1) {
                    var selectedIsForeign = false
                    var preferredGroup: androidx.media3.common.Tracks.Group? = null
                    var preferredIdx = -1
                    for (ag in audioGroups) {
                        for (ti in 0 until ag.length) {
                            if (!ag.isTrackSupported(ti)) continue
                            val fmt = ag.getTrackFormat(ti)
                            val langLow = (fmt.language ?: "").trim().lowercase()
                            val lblLow = (fmt.label ?: "").trim().lowercase()
                            val isPreferredLang = langLow in setOf("hr", "hrv", "en", "eng") ||
                                lblLow.contains("english") || lblLow.contains("eng") || lblLow.contains("hrv")
                            val isDubLang = langLow in setOf("pl", "pol", "ru", "rus", "es", "spa", "pt", "por", "fr", "fre", "fra", "de", "ger", "deu", "it", "ita") ||
                                lblLow.contains("polish") || lblLow.contains("polski") || lblLow.contains("lektor") ||
                                lblLow.contains("russian") || lblLow.contains("spanish") || lblLow.contains("latino")
                            if (ag.isTrackSelected(ti) && isDubLang) {
                                selectedIsForeign = true
                            }
                            if (preferredGroup == null && isPreferredLang) {
                                preferredGroup = ag
                                preferredIdx = ti
                            }
                        }
                    }
                    if (selectedIsForeign && preferredGroup != null && preferredIdx >= 0) {
                        exoPlayer.trackSelectionParameters = exoPlayer.trackSelectionParameters
                            .buildUpon()
                            .setOverrideForType(TrackSelectionOverride(preferredGroup.mediaTrackGroup, preferredIdx))
                            .build()
                    }
                }

                val hasPlayableAudioTrack = audioGroups.any { group ->
                    (0 until group.length).any { idx ->
                        group.isTrackSupported(idx) && group.isTrackSelected(idx)
                    }
                }

                if (totalAudioTracks > 0 && !hasPlayableAudioTrack && !exhaustedAllFallbacks) {
                    switchToFallbackStream("Nepodržan audio kodek (MKV)")
                    return
                }

                if (totalAudioTracks > 1 && !hasNotifiedMultiAudio) {
                    hasNotifiedMultiAudio = true
                    quickHudMessage = "🔊 Dostupno $totalAudioTracks audio jezika (OK → 🔊 Audio)"
                    quickHudTick++
                }
            }
        }
        exoPlayer.addListener(listener)

        onDispose {
            try {
                val finalPos = exoPlayer.currentPosition.coerceAtLeast(0L)
                val finalDur = exoPlayer.duration.coerceAtLeast(0L)
                val curUrl = latestActiveStreamUrl.ifBlank { latestDirectVideoUrl }
                val disposeKey = buildSubtitleDbKey(identifier, curUrl).ifBlank { identifier }
                PlaybackProgressStore.saveProgress(context, disposeKey, finalPos, finalDur)
                val curEpObj = latestSeriesEpisodes.getOrNull(latestCurrentEpisodeIndex)
                val epCtxDispose = parseEpisodeContext(identifier, latestMovieTitle, curUrl, latestResolvedMediaType)
                val finalSeason = curEpObj?.seasonNumber ?: epCtxDispose.season
                val finalEpisode = curEpObj?.episodeNumber ?: epCtxDispose.episode
                if ((curEpObj != null || epCtxDispose.isSeries) && finalSeason > 0 && finalEpisode > 0) {
                    val isNearEnd = finalDur > 120_000L && finalPos >= (finalDur * 0.95).toLong()
                    val nxtEp = latestNextEpisode
                    if (isNearEnd && nxtEp != null) {
                        PlaybackProgressStore.saveSeriesEpisodeProgress(
                            context = context,
                            seriesIdentifier = identifier,
                            seasonNumber = nxtEp.seasonNumber,
                            episodeNumber = nxtEp.episodeNumber,
                            fileUrl = nxtEp.fileUrl,
                            positionMs = 0L,
                            durationMs = 0L,
                            allowZeroStart = true
                        )
                    } else if (!isNearEnd && finalPos >= 45_000L) {
                        PlaybackProgressStore.saveSeriesEpisodeProgress(
                            context = context,
                            seriesIdentifier = identifier,
                            seasonNumber = finalSeason,
                            episodeNumber = finalEpisode,
                            fileUrl = curUrl,
                            positionMs = finalPos,
                            durationMs = finalDur
                        )
                    }
                }
                exoPlayer.removeListener(listener)
                exoPlayer.clearVideoSurface()
                exoPlayer.stop()
                exoPlayer.release()
                SupabaseRepository.trimMemoryCaches()
            } catch (_: Exception) {
            }
            activity?.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
            activity?.window?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        }
    }

    LaunchedEffect(exoPlayer, parsedCues, subtitleOffsetMs, identifier, directVideoUrl) {
        val activeProgressKey = buildSubtitleDbKey(identifier, directVideoUrl).ifBlank { identifier }
        var saveTick = 0
        while (true) {
            val pos = exoPlayer.currentPosition.coerceAtLeast(0L)
            val dur = exoPlayer.duration
            if (dur > 0 && duration != dur) duration = dur
            val nearOutro = nextEpisode != null && dur > 180_000L && (dur - pos) in 1L..45_000L
            if (showControls || nearOutro || pos == 0L) {
                currentPosition = pos
            }
            saveTick++
            if (saveTick >= 50) { // svakih ~10s
                saveTick = 0
                if (exoPlayer.isPlaying && pos >= 45_000L) {
                    PlaybackProgressStore.saveProgress(context, activeProgressKey, pos, exoPlayer.duration)
                    val curUrlTick = activeStreamUrl.ifBlank { directVideoUrl }
                    val curEpTick = seriesEpisodes.getOrNull(currentEpisodeIndex)
                    val epCtxTick = parseEpisodeContext(identifier, movieTitle, curUrlTick, resolvedMediaType)
                    val tickSeason = curEpTick?.seasonNumber ?: epCtxTick.season
                    val tickEpisode = curEpTick?.episodeNumber ?: epCtxTick.episode
                    if ((curEpTick != null || epCtxTick.isSeries) && tickSeason > 0 && tickEpisode > 0) {
                        PlaybackProgressStore.saveSeriesEpisodeProgress(
                            context = context,
                            seriesIdentifier = identifier,
                            seasonNumber = tickSeason,
                            episodeNumber = tickEpisode,
                            fileUrl = curUrlTick,
                            positionMs = pos,
                            durationMs = exoPlayer.duration
                        )
                    }
                }
            }

            if (parsedCues.isNotEmpty()) {
                val adjustedPos = pos - subtitleOffsetMs
                val activeCue = parsedCues.firstOrNull { adjustedPos in it.startMs..it.endMs }
                currentSubtitleText = activeCue?.text ?: ""
            } else {
                currentSubtitleText = ""
            }
            delay(200L)
        }
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(Color.Black)
            .focusRequester(rootFocusRequester)
            .focusable()
            .onPreviewKeyEvent { keyEvent ->
                val native = keyEvent.nativeKeyEvent
                val keyCode = native.keyCode

                if (showSwitchVersionPrompt || showQualityDialog || showSubtitleDialog || showAudioDialog || showFpsDialog) {
                    return@onPreviewKeyEvent false
                }

                if (keyCode == KeyEvent.KEYCODE_DPAD_CENTER || keyCode == KeyEvent.KEYCODE_ENTER) {
                    if (native.action == KeyEvent.ACTION_DOWN && native.repeatCount == 0) {
                        if (!showControls) {
                            showControls = true
                            controlsInteractionTick++
                            return@onPreviewKeyEvent true
                        }
                    }
                    if (showControls) {
                        controlsInteractionTick++
                    }
                    return@onPreviewKeyEvent false
                }

                if (!showControls && (keyCode == KeyEvent.KEYCODE_DPAD_LEFT || keyCode == KeyEvent.KEYCODE_DPAD_RIGHT)) {
                    val isForward = keyCode == KeyEvent.KEYCODE_DPAD_RIGHT
                    if (native.action == KeyEvent.ACTION_DOWN) {
                        val stepMs = if (native.repeatCount == 0) 15_000L else 12_000L
                        isContinuousSeeking = native.repeatCount > 0
                        val targetPos = if (isForward) {
                            (exoPlayer.currentPosition + stepMs).coerceAtMost(duration.coerceAtLeast(0L))
                        } else {
                            (exoPlayer.currentPosition - stepMs).coerceAtLeast(0L)
                        }
                        exoPlayer.seekTo(targetPos)
                        currentPosition = targetPos
                        quickHudMessage = if (isContinuousSeeking) {
                            "${if (isForward) "⏩" else "⏪"} ${formatTime(targetPos)} / ${formatTime(duration)}"
                        } else {
                            "${if (isForward) "+15s ↻" else "↺ -15s"}  (${formatTime(targetPos)})"
                        }
                        quickHudTick++
                        return@onPreviewKeyEvent true
                    } else if (native.action == KeyEvent.ACTION_UP) {
                        isContinuousSeeking = false
                        quickHudTick++
                        return@onPreviewKeyEvent true
                    }
                }

                if (!showControls && (keyCode == KeyEvent.KEYCODE_DPAD_UP || keyCode == KeyEvent.KEYCODE_DPAD_DOWN)) {
                    if (native.action == KeyEvent.ACTION_DOWN) {
                        showControls = true
                        controlsInteractionTick++
                        return@onPreviewKeyEvent true
                    }
                }

                if (showControls && native.action == KeyEvent.ACTION_DOWN) {
                    controlsInteractionTick++
                }
                false
            }
            .clickable {
                if (!showControls) {
                    showControls = true
                    controlsInteractionTick++
                } else {
                    if (exoPlayer.isPlaying) exoPlayer.pause() else exoPlayer.play()
                    controlsInteractionTick++
                }
            }
    ) {
        AndroidView(
            factory = { ctx ->
                PlayerView(ctx).apply {
                    player = exoPlayer
                    useController = false
                    resizeMode = videoResizeMode
                    layoutParams = FrameLayout.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.MATCH_PARENT
                    )
                }
            },
            update = { playerView ->
                playerView.resizeMode = videoResizeMode
                val contentFrame = playerView.findViewById<AspectRatioFrameLayout>(
                    androidx.media3.ui.R.id.exo_content_frame
                )
                contentFrame?.let { frame ->
                    frame.resizeMode = videoResizeMode
                    if (detectedWidth > 0 && detectedHeight > 0) {
                        frame.setAspectRatio(detectedWidth.toFloat() / detectedHeight.toFloat())
                    }
                    frame.requestLayout()
                }
                playerView.requestLayout()
            },
            modifier = Modifier.fillMaxSize()
        )

        if (isBuffering) {
            CircularProgressIndicator(
                color = Color.Red,
                modifier = Modifier.align(Alignment.Center).size(52.dp)
            )
        }

        if (playbackErrorMessage.isNotEmpty() && !isBuffering) {
            Box(
                modifier = Modifier
                    .align(Alignment.TopCenter)
                    .padding(top = 84.dp, start = 36.dp, end = 36.dp)
                    .background(Color(0xFF1A1A1A), RoundedCornerShape(12.dp))
                    .border(1.5.dp, Color.Red, RoundedCornerShape(12.dp))
                    .padding(horizontal = 24.dp, vertical = 16.dp)
            ) {
                Text(
                    text = playbackErrorMessage,
                    color = Color.White,
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Medium,
                    textAlign = TextAlign.Center
                )
            }
        }

        if (quickHudMessage.isNotEmpty() && !showControls) {
            Box(
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .padding(bottom = if (currentSubtitleText.isNotEmpty()) 84.dp else 26.dp)
                    .background(Color.Black.copy(alpha = 0.82f), RoundedCornerShape(10.dp))
                    .border(1.5.dp, Color.White.copy(alpha = 0.65f), RoundedCornerShape(10.dp))
                    .padding(horizontal = 20.dp, vertical = 10.dp)
            ) {
                Text(
                    text = quickHudMessage,
                    color = Color.White,
                    fontSize = 17.sp,
                    fontWeight = FontWeight.Bold
                )
            }
        }

        if (currentSubtitleText.isNotEmpty()) {
            Box(
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .padding(bottom = if (showControls) 95.dp else 36.dp, start = 32.dp, end = 32.dp)
                    .background(Color.Black.copy(alpha = 0.72f), RoundedCornerShape(6.dp))
                    .padding(horizontal = 14.dp, vertical = 6.dp)
            ) {
                Text(
                    text = currentSubtitleText,
                    color = Color.White,
                    fontSize = 20.sp,
                    fontWeight = FontWeight.Medium,
                    textAlign = TextAlign.Center
                )
            }
        }

        if (isInOutroWindow && nextEpisode != null && onSelectEpisodeIndex != null) {
            val nextNowFocus = remember { FocusRequester() }
            val nextNowInteraction = remember { MutableInteractionSource() }
            val isNextNowFocused by nextNowInteraction.collectIsFocusedAsState()
            val cancelNextInteraction = remember { MutableInteractionSource() }
            val isCancelNextFocused by cancelNextInteraction.collectIsFocusedAsState()

            LaunchedEffect(nextEpisode.fileUrl, showControls) {
                if (!showControls) {
                    delay(80L)
                    try { nextNowFocus.requestFocus() } catch (_: Exception) {}
                }
            }

            Box(
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .padding(top = if (showControls) 76.dp else 28.dp, end = 28.dp)
                    .widthIn(max = 390.dp)
                    .background(Color(0xFF141821), RoundedCornerShape(14.dp))
                    .border(1.5.dp, Color.White.copy(alpha = 0.45f), RoundedCornerShape(14.dp))
                    .padding(16.dp)
            ) {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        text = "SLJEDEĆA EPIZODA ZA ${nextEpisodeCountdownSec}s",
                        color = Color(0xFFFF5252),
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Bold
                    )
                    Text(
                        text = "S${nextEpisode.seasonNumber.toString().padStart(2, '0')}E${nextEpisode.episodeNumber.toString().padStart(2, '0')} • ${nextEpisode.title}",
                        color = Color.White,
                        fontSize = 14.sp,
                        fontWeight = FontWeight.Bold,
                        maxLines = 2
                    )
                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        Box(
                            modifier = Modifier
                                .height(36.dp)
                                .focusRequester(nextNowFocus)
                                .background(
                                    color = if (isNextNowFocused) Color.White else Color(0xFFE50914),
                                    shape = RoundedCornerShape(8.dp)
                                )
                                .border(
                                    width = if (isNextNowFocused) 2.dp else 0.dp,
                                    color = Color.White,
                                    shape = RoundedCornerShape(8.dp)
                                )
                                .clickable(interactionSource = nextNowInteraction, indication = null) {
                                    nextEpisodeAutoLaunched = true
                                    onSelectEpisodeIndex(currentEpisodeIndex + 1)
                                }
                                .padding(horizontal = 14.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Text(
                                text = "▶ Pokreni odmah",
                                color = if (isNextNowFocused) Color.Black else Color.White,
                                fontSize = 12.sp,
                                fontWeight = FontWeight.Bold
                            )
                        }
                        Box(
                            modifier = Modifier
                                .height(36.dp)
                                .background(
                                    color = if (isCancelNextFocused) Color(0xFF3A3F4B) else Color(0xFF222630),
                                    shape = RoundedCornerShape(8.dp)
                                )
                                .border(
                                    width = if (isCancelNextFocused) 2.dp else 1.dp,
                                    color = if (isCancelNextFocused) Color.White else Color.Gray,
                                    shape = RoundedCornerShape(8.dp)
                                )
                                .clickable(interactionSource = cancelNextInteraction, indication = null) {
                                    nextEpisodeDismissed = true
                                    val curCancelUrl = activeStreamUrl.ifBlank { directVideoUrl }
                                    val cancelKey = buildSubtitleDbKey(identifier, curCancelUrl).ifBlank { identifier }
                                    PlaybackProgressStore.clearProgress(context, cancelKey)
                                    PlaybackProgressStore.saveSeriesEpisodeProgress(
                                        context = context,
                                        seriesIdentifier = identifier,
                                        seasonNumber = nextEpisode.seasonNumber,
                                        episodeNumber = nextEpisode.episodeNumber,
                                        fileUrl = nextEpisode.fileUrl,
                                        positionMs = 0L,
                                        durationMs = 0L,
                                        allowZeroStart = true
                                    )
                                    if (exoPlayer.playbackState == Player.STATE_ENDED || (duration > 0L && duration - currentPosition <= 4_000L)) {
                                        exoPlayer.stop()
                                        onNavigateBack()
                                    } else {
                                        try { rootFocusRequester.requestFocus() } catch (_: Exception) {}
                                    }
                                }
                                .padding(horizontal = 12.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Text(
                                text = "Odustani",
                                color = Color.White,
                                fontSize = 12.sp,
                                fontWeight = FontWeight.SemiBold
                            )
                        }
                    }
                }
            }
        }

        if (showControls) {
            LaunchedEffect(Unit) {
                try {
                    centerPauseFocusRequester.requestFocus()
                } catch (_: Exception) {
                }
            }

            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .background(Color.Black.copy(alpha = 0.45f))
            ) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .align(Alignment.TopCenter)
                        .padding(horizontal = 14.dp, vertical = 12.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween
                    ) {
                        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.weight(1f)) {
                            PlayerFocusableIconButton(
                                onClick = {
                                    exoPlayer.stop()
                                    onNavigateBack()
                                },
                                contentDescription = "Natrag",
                                sizeDp = 38
                            ) {
                                Icon(
                                    Icons.Default.ArrowBack,
                                    contentDescription = "Natrag",
                                    tint = Color.White,
                                    modifier = Modifier.size(20.dp)
                                )
                            }
                            Spacer(modifier = Modifier.width(8.dp))
                            Text(
                                text = movieTitle,
                                color = Color.White,
                                fontSize = 15.sp,
                                fontWeight = FontWeight.Bold,
                                maxLines = 1
                            )
                        }

                        Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                            PlayerChipButton(
                                label = "↺ Početak",
                                onClick = {
                                    val resetKey = buildSubtitleDbKey(identifier, directVideoUrl).ifBlank { identifier }
                                    PlaybackProgressStore.clearProgress(context, resetKey)
                                    exoPlayer.seekTo(0L)
                                    exoPlayer.play()
                                    controlsInteractionTick++
                                }
                            )

                            PlayerChipButton(
                                label = "■ Stop",
                                onClick = {
                                    exoPlayer.pause()
                                    exoPlayer.seekTo(0L)
                                    controlsInteractionTick++
                                }
                            )

                            val formatLabel = when (videoResizeMode) {
                                AspectRatioFrameLayout.RESIZE_MODE_ZOOM -> "📐 Zoom"
                                AspectRatioFrameLayout.RESIZE_MODE_FILL -> "📐 16:9"
                                else -> "📐 Original"
                            }
                            PlayerChipButton(
                                label = formatLabel,
                                isHighlighted = videoResizeMode != AspectRatioFrameLayout.RESIZE_MODE_FIT,
                                onClick = {
                                    videoResizeMode = when (videoResizeMode) {
                                        AspectRatioFrameLayout.RESIZE_MODE_FIT -> AspectRatioFrameLayout.RESIZE_MODE_ZOOM
                                        AspectRatioFrameLayout.RESIZE_MODE_ZOOM -> AspectRatioFrameLayout.RESIZE_MODE_FILL
                                        else -> AspectRatioFrameLayout.RESIZE_MODE_FIT
                                    }
                                    quickHudMessage = when (videoResizeMode) {
                                        AspectRatioFrameLayout.RESIZE_MODE_ZOOM -> "📐 Format slike: Zoom (puni ekran bez izobličenja)"
                                        AspectRatioFrameLayout.RESIZE_MODE_FILL -> "📐 Format slike: 16:9 (puni ekran bez rezanja)"
                                        else -> "📐 Format slike: Original"
                                    }
                                    quickHudTick++
                                    controlsInteractionTick++
                                }
                            )

                            if (nextEpisode != null && onSelectEpisodeIndex != null) {
                                PlayerChipButton(
                                    label = "⏭ Sljedeća ep.",
                                    isHighlighted = true,
                                    onClick = {
                                        controlsInteractionTick++
                                        nextEpisodeAutoLaunched = true
                                        onSelectEpisodeIndex(currentEpisodeIndex + 1)
                                    }
                                )
                            }

                            if (hasMultipleAudioTracks) {
                                PlayerChipButton(
                                    label = "🔊 Audio",
                                    isHighlighted = true,
                                    onClick = {
                                        controlsInteractionTick++
                                        showAudioDialog = true
                                    }
                                )
                            }

                            if (availableVersions.size > 1) {
                                PlayerChipButton(
                                    label = "⚙ Verzije (${availableVersions.size})",
                                    isHighlighted = true,
                                    onClick = {
                                        controlsInteractionTick++
                                        showQualityDialog = true
                                    }
                                )
                            }

                            PlayerChipButton(
                                label = when {
                                    isTranslatingSubtitles -> "CC 🌐..."
                                    activeSubtitleName != null -> "CC ✓"
                                    else -> "CC Titlovi"
                                },
                                isHighlighted = activeSubtitleName != null,
                                onClick = {
                                    controlsInteractionTick++
                                    showSubtitleDialog = true
                                    if (subtitleList.isEmpty() && !isLoadingSubtitles) {
                                        isLoadingSubtitles = true
                                        coroutineScope.launch {
                                            val cleanId = extractArchiveItemId(identifier, directVideoUrl)
                                            val sbItem = resolveSupabaseItemForPlayback(identifier, directVideoUrl)
                                            val archiveOnly = isConcertTitleOrId(identifier, movieTitle)
                                            subtitleList = searchAllSubtitles(
                                                rawIdentifier = identifier,
                                                archiveItemId = cleanId,
                                                movieTitle = movieTitle,
                                                movieYear = resolvedMovieYear,
                                                directVideoUrl = directVideoUrl,
                                                mediaTypeHint = resolvedMediaType ?: sbItem?.mediaType,
                                                tmdbIdHint = sbItem?.tmdbId ?: 0,
                                                archiveOnly = archiveOnly
                                            )
                                            isLoadingSubtitles = false
                                        }
                                    }
                                }
                            )
                        }
                    }

                    if (parsedCues.isNotEmpty()) {
                        Column(
                            modifier = Modifier.align(Alignment.End),
                            horizontalAlignment = Alignment.End,
                            verticalArrangement = Arrangement.spacedBy(5.dp)
                        ) {
                            PlayerChipButton(
                                label = "-0.5s",
                                modifier = Modifier.width(64.dp),
                                onClick = {
                                    subtitleOffsetMs -= 500L
                                    controlsInteractionTick++
                                }
                            )
                            PlayerChipButton(
                                label = "+0.5s",
                                modifier = Modifier.width(64.dp),
                                onClick = {
                                    subtitleOffsetMs += 500L
                                    controlsInteractionTick++
                                }
                            )
                        }
                    }
                }

                Row(
                    modifier = Modifier.align(Alignment.Center),
                    horizontalArrangement = Arrangement.spacedBy(24.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    PlayerFocusableIconButton(
                        onClick = {
                            exoPlayer.seekTo(0L)
                            controlsInteractionTick++
                        },
                        contentDescription = "Početak",
                        sizeDp = 52
                    ) {
                        Icon(Icons.Default.SkipPrevious, contentDescription = "Početak", tint = Color.White, modifier = Modifier.size(32.dp))
                    }

                    PlayerFocusableIconButton(
                        onClick = {
                            exoPlayer.seekTo((currentPosition - 15000L).coerceAtLeast(0L))
                            controlsInteractionTick++
                        },
                        contentDescription = "Natrag 15s",
                        sizeDp = 52
                    ) {
                        Icon(Icons.Default.Replay10, contentDescription = "Natrag 15s", tint = Color.White, modifier = Modifier.size(32.dp))
                    }

                    PlayerFocusableIconButton(
                        onClick = {
                            if (exoPlayer.isPlaying) exoPlayer.pause() else exoPlayer.play()
                            controlsInteractionTick++
                        },
                        contentDescription = "Pauza / Nastavi",
                        sizeDp = 64,
                        isPrimary = true,
                        modifier = Modifier.focusRequester(centerPauseFocusRequester)
                    ) {
                        Icon(
                            imageVector = if (isPlaying) Icons.Default.Pause else Icons.Default.PlayArrow,
                            contentDescription = "Play/Pause",
                            tint = Color.Black,
                            modifier = Modifier.size(40.dp)
                        )
                    }

                    PlayerFocusableIconButton(
                        onClick = {
                            exoPlayer.seekTo((currentPosition + 15000L).coerceAtMost(duration))
                            controlsInteractionTick++
                        },
                        contentDescription = "Naprijed 15s",
                        sizeDp = 52
                    ) {
                        Icon(Icons.Default.Forward10, contentDescription = "Naprijed 15s", tint = Color.White, modifier = Modifier.size(32.dp))
                    }
                }

                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .align(Alignment.BottomCenter)
                        .padding(horizontal = 24.dp, vertical = 14.dp)
                ) {
                    Slider(
                        value = if (duration > 0) currentPosition.toFloat() else 0f,
                        onValueChange = {
                            exoPlayer.seekTo(it.toLong())
                            controlsInteractionTick++
                        },
                        valueRange = 0f..(if (duration > 0) duration.toFloat() else 1f),
                        colors = SliderDefaults.colors(
                            thumbColor = Color.White,
                            activeTrackColor = Color.Red,
                            inactiveTrackColor = Color.Gray
                        )
                    )
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        val activeVer = selectedVersion ?: availableVersions.firstOrNull {
                            urlsMatchArchiveFile(it.url, activeStreamUrl)
                        }
                        val effectiveHeight = detectedHeight.takeIf { it > 0 } ?: (activeVer?.height ?: 0)
                        val effectiveWidth = detectedWidth.takeIf { it > 0 } ?: (activeVer?.width ?: 0)
                        val effectiveSize = detectedSizeBytes.takeIf { it > 0L } ?: (activeVer?.sizeBytes ?: 0L)

                        val resLabel = when {
                            effectiveHeight >= 2000 || effectiveWidth >= 3800 -> "4K"
                            effectiveHeight >= 1000 || effectiveWidth >= 1900 -> "1080p"
                            effectiveHeight >= 700 || effectiveWidth >= 1260 -> "720p"
                            effectiveHeight >= 460 -> "480p"
                            effectiveHeight > 0 -> "${effectiveHeight}p"
                            else -> ""
                        }
                        val fpsPart = if (detectedVideoFps > 0f) "${formatFpsShort(detectedVideoFps)} fps" else ""
                        val sizePart = formatFileSizeHuman(effectiveSize)
                        val streamMeta = listOf(resLabel, fpsPart, sizePart)
                            .filter { it.isNotBlank() }
                            .joinToString(" • ")

                        val syncText = if (subtitleOffsetMs != 0L) "  |  Titl pomak: ${subtitleOffsetMs / 1000.0}s" else ""
                        val subFpsText = when {
                            appliedFpsConversionLabel.isNotEmpty() -> "  |  Titl FPS: $appliedFpsConversionLabel"
                            activeSubtitleFps > 0f -> "  |  Titl FPS: ${formatFpsShort(activeSubtitleFps)}"
                            else -> ""
                        }
                        val mediaInfoText = if (streamMeta.isNotEmpty()) "  |  $streamMeta" else ""

                        Text(
                            text = "${formatTime(currentPosition)} / ${formatTime(duration)}$mediaInfoText$subFpsText$syncText",
                            color = Color.White,
                            fontSize = 14.sp,
                            fontWeight = FontWeight.Medium
                        )
                    }
                }
            }
        }

        if (showAudioDialog) {
            AlertDialog(
                onDismissRequest = { showAudioDialog = false },
                containerColor = Color(0xFF1A1A1A),
                title = { Text("Odaberi audio jezik", color = Color.White) },
                text = {
                    LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        val audioGroups = exoPlayer.currentTracks.groups.filter { it.type == C.TRACK_TYPE_AUDIO }
                        var counter = 0
                        audioGroups.forEach { group ->
                            for (trackIndex in 0 until group.length) {
                                counter++
                                val trackNum = counter
                                val format = group.getTrackFormat(trackIndex)
                                val displayLabel = formatAudioTrackLabel(format.language, format.label, trackNum)
                                val isSelected = group.isTrackSelected(trackIndex)

                                item {
                                    DialogFocusableRow(
                                        label = displayLabel,
                                        isSelected = isSelected,
                                        onClick = {
                                            exoPlayer.trackSelectionParameters = exoPlayer.trackSelectionParameters
                                                .buildUpon()
                                                .setOverrideForType(TrackSelectionOverride(group.mediaTrackGroup, trackIndex))
                                                .build()
                                            showAudioDialog = false
                                        }
                                    )
                                }
                            }
                        }
                    }
                },
                confirmButton = {
                    TextButton(onClick = { showAudioDialog = false }) {
                        Text("Zatvori", color = Color.Red)
                    }
                }
            )
        }

        if (showSwitchVersionPrompt) {
            AlertDialog(
                onDismissRequest = {
                    showSwitchVersionPrompt = false
                    switchPromptDismissedForUrl = activeStreamUrl
                },
                containerColor = Color(0xFF1A1A1A),
                title = { Text("Prebaciti na drugu verziju?", color = Color.White, fontWeight = FontWeight.Bold) },
                text = {
                    Text(
                        "Trenutna verzija se sporo učitava ili zapinje. Želiš li prebaciti na drugu dostupnu verziju?",
                        color = Color.LightGray,
                        fontSize = 14.sp
                    )
                },
                confirmButton = {
                    TextButton(
                        onClick = {
                            showSwitchVersionPrompt = false
                            switchToFallbackStream("Zastoj")
                        }
                    ) {
                        Text("Da, prebaci", color = Color.Red, fontWeight = FontWeight.Bold)
                    }
                },
                dismissButton = {
                    TextButton(
                        onClick = {
                            showSwitchVersionPrompt = false
                            switchPromptDismissedForUrl = activeStreamUrl
                        }
                    ) {
                        Text("Ne, ostani", color = Color.LightGray)
                    }
                }
            )
        }

        if (showQualityDialog) {
            AlertDialog(
                onDismissRequest = { showQualityDialog = false },
                containerColor = Color(0xFF1A1A1A),
                title = { Text("Odaberi verziju / rezoluciju", color = Color.White) },
                text = {
                    LazyColumn(
                        modifier = Modifier.heightIn(max = 340.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp)
                    ) {
                        items(availableVersions) { version ->
                            val isSelected = version == selectedVersion || urlsMatchArchiveFile(version.url, activeStreamUrl)
                            DialogFocusableRow(
                                label = version.label,
                                isSelected = isSelected,
                                onClick = {
                                    val savedPos = exoPlayer.currentPosition.coerceAtLeast(0L)
                                    userLockedVersion = true
                                    selectedVersion = version
                                    activeStreamUrl = version.url
                                    detectedSizeBytes = version.sizeBytes
                                    detectedHeight = version.height
                                    detectedWidth = version.width
                                    detectedVideoFps = 0f
                                    duration = 0L
                                    isBuffering = true
                                    playbackErrorMessage = ""
                                    triedAlternativeUrls = emptySet()
                                    midStreamRetryCount = 0
                                    stallCountForCurrentStream = 0
                                    exhaustedAllFallbacks = false
                                    fallbackAttemptsUsed = 0
                                    streamAttemptToken++
                                    subtitleOffsetMs = 0L
                                    quickHudMessage = "⏳ Učitavam: ${version.label}"
                                    quickHudTick++
                                    startStreamDirect(version.url, savedPos)
                                    showQualityDialog = false

                                    val newCleanId = extractArchiveItemId(identifier, version.url)
                                    if (rawActiveCues.isEmpty() || subtitleList.isEmpty()) {
                                        coroutineScope.launch {
                                            isLoadingSubtitles = true
                                            val sbItem = resolveSupabaseItemForPlayback(identifier, version.url)
                                            val dbKey = buildSubtitleDbKey(identifier, version.url)
                                            val safeSlug = dbKey.replace(Regex("[^a-zA-Z0-9._-]"), "_").take(90)
                                            val cacheFile = File(context.cacheDir, "sub_hr_v5_$safeSlug.json")
                                            val cloud = fetchSubtitleFromSupabase(dbKey)
                                            if (cloud != null && cloud.second.isNotEmpty()) {
                                                val dbOptName = "🇭🇷 Baza titlova (${cloud.first})"
                                                cachedAutoTranslatedCues = cloud.second
                                                activeSubtitleName = dbOptName
                                                rawActiveCues = cloud.second
                                                subtitleList = listOf(
                                                    PlayerSubtitleOption(dbOptName, "HR-DB", "cached://$safeSlug")
                                                ) + subtitleList
                                                isLoadingSubtitles = false
                                                quickHudMessage = "💬 Titlovi učitani iz baze"
                                                quickHudTick++
                                                return@launch
                                            }
                                            val subs = searchAllSubtitles(
                                                rawIdentifier = identifier,
                                                archiveItemId = newCleanId,
                                                movieTitle = movieTitle,
                                                movieYear = resolvedMovieYear,
                                                directVideoUrl = version.url,
                                                mediaTypeHint = resolvedMediaType ?: sbItem?.mediaType,
                                                tmdbIdHint = sbItem?.tmdbId ?: 0,
                                                archiveOnly = isConcertTitleOrId(identifier, movieTitle)
                                            )
                                            isLoadingSubtitles = false
                                            if (subs.isNotEmpty()) {
                                                subtitleList = subs
                                                val bestSub = pickBestSubtitleOption(subs, 0f)
                                                val cues = parseSrtContent(downloadSubtitleText(bestSub))
                                                if (cues.isNotEmpty()) {
                                                    if (isCroatianOrRegionalSubtitle(bestSub, cues)) {
                                                        activeSubtitleName = bestSub.fileName
                                                        rawActiveCues = cues
                                                        quickHudMessage = "💬 Titlovi: [${bestSub.language}] ${bestSub.fileName}"
                                                        quickHudTick++
                                                    } else {
                                                        val autoName = "🇭🇷 Baza titlova (${bestSub.fileName})"
                                                        activeSubtitleName = autoName
                                                        rawActiveCues = cues
                                                        isTranslatingSubtitles = true
                                                        val trCues = translateCuesToCroatian(cues, cacheFile, 0f) { partial ->
                                                            if (activeSubtitleName == autoName && partial.isNotEmpty()) {
                                                                rawActiveCues = partial
                                                            }
                                                        }
                                                        isTranslatingSubtitles = false
                                                        if (trCues.isNotEmpty()) {
                                                            cachedAutoTranslatedCues = trCues
                                                            rawActiveCues = trCues
                                                            subtitleList = listOf(PlayerSubtitleOption(autoName, "HR-DB", "cached://$safeSlug")) + subs
                                                            saveSubtitleToSupabase(dbKey, bestSub.fileName, trCues)
                                                            quickHudMessage = "✅ Prevedeno na hrvatski"
                                                            quickHudTick++
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            )
                        }
                    }
                },
                confirmButton = {
                    TextButton(onClick = { showQualityDialog = false }) {
                        Text("Zatvori", color = Color.Red)
                    }
                }
            )
        }

        if (showSubtitleDialog) {
            val videoFpsHint = if (detectedVideoFps > 0f) " (Video: ${formatFpsShort(detectedVideoFps)} fps)" else ""
            AlertDialog(
                onDismissRequest = { showSubtitleDialog = false },
                containerColor = Color(0xFF1A1A1A),
                title = { Text("Odaberi titlove$videoFpsHint", color = Color.White) },
                text = {
                    if (isLoadingSubtitles) {
                        Box(modifier = Modifier.fillMaxWidth().height(100.dp), contentAlignment = Alignment.Center) {
                            CircularProgressIndicator(color = Color.Red)
                        }
                    } else {
                        LazyColumn(
                            modifier = Modifier.heightIn(max = 320.dp),
                            verticalArrangement = Arrangement.spacedBy(8.dp)
                        ) {
                            item {
                                DialogFocusableRow(
                                    label = "Isključi titlove",
                                    isSelected = activeSubtitleName == null,
                                    onClick = {
                                        activeSubtitleName = null
                                        activeSubtitleFps = 0f
                                        manualFpsRatio = 1.0f
                                        manualFpsLabel = ""
                                        rawActiveCues = emptyList()
                                        parsedCues = emptyList()
                                        appliedFpsConversionLabel = ""
                                        currentSubtitleText = ""
                                        subtitleOffsetMs = 0L
                                        showSubtitleDialog = false
                                    }
                                )
                            }

                            if (rawActiveCues.isNotEmpty() && activeSubtitleName != null) {
                                item {
                                    val speedLabel = when (manualFpsLabel) {
                                        "23.98→25" -> "23.976 → 25 fps"
                                        "25→23.98" -> "25 → 23.976 fps"
                                        "" -> "Normalno"
                                        else -> manualFpsLabel
                                    }
                                    DialogFocusableRow(
                                        label = "⏱ Brzina titla: $speedLabel (klikni za promjenu)",
                                        isSelected = manualFpsLabel.isNotEmpty(),
                                        onClick = {
                                            when (manualFpsLabel) {
                                                "" -> {
                                                    manualFpsRatio = 23.976f / 25.0f
                                                    manualFpsLabel = "23.98→25"
                                                    quickHudMessage = "🎞️ Brzina titla: 23.976 → 25 fps"
                                                }
                                                "23.98→25" -> {
                                                    manualFpsRatio = 25.0f / 23.976f
                                                    manualFpsLabel = "25→23.98"
                                                    quickHudMessage = "🎞️ Brzina titla: 25 → 23.976 fps"
                                                }
                                                else -> {
                                                    manualFpsRatio = 1.0f
                                                    manualFpsLabel = ""
                                                    quickHudMessage = "🎞️ Brzina titla: Normalno (1:1)"
                                                }
                                            }
                                            quickHudTick++
                                        }
                                    )
                                }
                                item {
                                    val fpsBtnSuffix = if (manualFpsLabel.isNotEmpty()) " ($manualFpsLabel)" else ""
                                    DialogFocusableRow(
                                        label = "⚙ Svi FPS profili titla$fpsBtnSuffix",
                                        isSelected = false,
                                        onClick = {
                                            showSubtitleDialog = false
                                            showFpsDialog = true
                                        }
                                    )
                                }
                            }

                            if (subtitleOffsetMs != 0L && activeSubtitleName != null) {
                                item {
                                    DialogFocusableRow(
                                        label = "↺ Resetiraj pomak titla (${String.format(Locale.US, "%+.1f", subtitleOffsetMs / 1000.0)}s)",
                                        isSelected = false,
                                        onClick = {
                                            subtitleOffsetMs = 0L
                                            showSubtitleDialog = false
                                            quickHudMessage = "💬 Pomak titla resetiran na 0.0s"
                                            quickHudTick++
                                        }
                                    )
                                }
                            }

                            if (rawActiveCues.isNotEmpty() && activeSubtitleName != null && !activeSubtitleName!!.startsWith("🇭🇷 Baza titlova") && !isTranslatingSubtitles) {
                                item {
                                    DialogFocusableRow(
                                        label = "🌐 Prevedi na hrvatski i spremi u bazu",
                                        isSelected = false,
                                        onClick = {
                                            val sourceName = activeSubtitleName ?: "titl"
                                            val sourceFps = activeSubtitleFps
                                            val cuesToTranslate = rawActiveCues
                                            showSubtitleDialog = false
                                            coroutineScope.launch {
                                                isTranslatingSubtitles = true
                                                quickHudMessage = "🌐 Prevodim titlove na hrvatski..."
                                                quickHudTick++
                                                val dbKey = buildSubtitleDbKey(identifier, directVideoUrl)
                                                val safeSlug = dbKey.replace(Regex("[^a-zA-Z0-9._-]"), "_").take(90)
                                                val cacheFile = File(context.cacheDir, "sub_hr_v5_$safeSlug.json")
                                                val translated = translateCuesToCroatian(cuesToTranslate, cacheFile, sourceFps)
                                                isTranslatingSubtitles = false
                                                if (translated.isNotEmpty()) {
                                                    val autoName = "🇭🇷 Baza titlova ($sourceName)"
                                                    cachedAutoTranslatedCues = translated
                                                    subtitleList = listOf(
                                                        PlayerSubtitleOption(
                                                            fileName = autoName,
                                                            language = "HR-DB",
                                                            downloadUrl = "cached://$safeSlug",
                                                            fps = sourceFps
                                                        )
                                                    ) + subtitleList.filterNot { it.fileName == autoName }
                                                    activeSubtitleName = autoName
                                                    activeSubtitleFps = sourceFps
                                                    rawActiveCues = translated
                                                    val storedSourceName = if (sourceFps > 0f) {
                                                        "$sourceName [${formatFpsShort(sourceFps)}fps]"
                                                    } else {
                                                        sourceName
                                                    }
                                                    val savedInCloud = saveSubtitleToSupabase(dbKey, storedSourceName, translated)
                                                    quickHudMessage = if (savedInCloud) {
                                                        "✅ Prevedeno i spremljeno u bazu"
                                                    } else {
                                                        "✅ Prevedeno na hrvatski"
                                                    }
                                                    quickHudTick++
                                                }
                                            }
                                        }
                                    )
                                }
                            }

                            if (subtitleList.isEmpty()) {
                                item {
                                    Text("Nema pronađenih titlova za ovaj zapis.", color = Color.Gray, fontSize = 14.sp)
                                }
                            } else {
                                items(subtitleList) { sub ->
                                    val fpsBadge = if (sub.fps > 0f) " • ${formatFpsShort(sub.fps)} fps" else ""
                                    DialogFocusableRow(
                                        label = "[${sub.language}$fpsBadge] ${sub.fileName}",
                                        isSelected = activeSubtitleName == sub.fileName,
                                        onClick = {
                                            val hadOffset = subtitleOffsetMs != 0L || manualFpsLabel.isNotEmpty()
                                            activeSubtitleName = sub.fileName
                                            activeSubtitleFps = sub.fps
                                            manualFpsRatio = 1.0f
                                            manualFpsLabel = ""
                                            subtitleOffsetMs = 0L
                                            appliedFpsConversionLabel = ""
                                            lastNotifiedFpsKey = ""
                                            currentSubtitleText = ""
                                            showSubtitleDialog = false
                                            if (sub.downloadUrl.startsWith("cached://") && cachedAutoTranslatedCues.isNotEmpty()) {
                                                subtitleOffsetMs = 0L
                                                rawActiveCues = cachedAutoTranslatedCues
                                                quickHudMessage = if (hadOffset) "💬 Novi titl učitan (pomak resetiran na 0.0s)" else "💬 Učitan HR titl"
                                                quickHudTick++
                                            } else {
                                                coroutineScope.launch {
                                                    val srtContent = downloadSubtitleText(sub)
                                                    val parsed = parseSrtContent(srtContent, detectedVideoFps.takeIf { it > 15f } ?: sub.fps.takeIf { it > 15f } ?: 23.976f)
                                                    subtitleOffsetMs = 0L
                                                    manualFpsRatio = 1.0f
                                                    manualFpsLabel = ""
                                                    rawActiveCues = parsed
                                                    quickHudMessage = if (hadOffset) {
                                                        "💬 [${sub.language}] učitan (pomak resetiran na 0.0s)"
                                                    } else {
                                                        "💬 Titlovi: [${sub.language}] ${sub.fileName}"
                                                    }
                                                    quickHudTick++
                                                }
                                            }
                                        }
                                    )
                                }
                            }
                        }
                    }
                },
                confirmButton = {
                    TextButton(onClick = { showSubtitleDialog = false }) {
                        Text("Zatvori", color = Color.Red)
                    }
                }
            )
        }

        if (showFpsDialog) {
            val videoFpsInfo = if (detectedVideoFps > 0f) " • Video: ${formatFpsShort(detectedVideoFps)} fps" else ""
            val fpsOptions = listOf(
                Triple("Originalna brzina (1:1 • bez promjene)", 1.0f, ""),
                Triple("25 → 23.976 fps (PAL titl na 24p/NTSC video • uspori)", 25.0f / 23.976f, "25→23.98"),
                Triple("23.976 → 25 fps (24p/NTSC titl na PAL video • ubrzaj)", 23.976f / 25.0f, "23.98→25"),
                Triple("24 → 23.976 fps (kino 24p titl na 23.976 video)", 24.0f / 23.976f, "24→23.98"),
                Triple("23.976 → 24 fps (23.976 titl na kino 24p video)", 23.976f / 24.0f, "23.98→24"),
                Triple("25 → 24 fps (PAL titl na kino 24p video)", 25.0f / 24.0f, "25→24"),
                Triple("24 → 25 fps (kino 24p titl na PAL video)", 24.0f / 25.0f, "24→25")
            )
            AlertDialog(
                onDismissRequest = { showFpsDialog = false },
                containerColor = Color(0xFF1A1A1A),
                title = { Text("Ručna prilagodba FPS-a titla$videoFpsInfo", color = Color.White) },
                text = {
                    LazyColumn(
                        modifier = Modifier.heightIn(max = 320.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp)
                    ) {
                        items(fpsOptions) { (optLabel, optRatio, optShort) ->
                            val isSelectedOpt = if (optShort.isEmpty()) {
                                manualFpsLabel.isEmpty()
                            } else {
                                manualFpsLabel == optShort
                            }
                            DialogFocusableRow(
                                label = optLabel,
                                isSelected = isSelectedOpt,
                                onClick = {
                                    manualFpsRatio = optRatio
                                    manualFpsLabel = optShort
                                    showFpsDialog = false
                                    quickHudMessage = if (optShort.isEmpty()) {
                                        "🎞️ Vraćena izvorna brzina titla (1:1)"
                                    } else {
                                        "🎞️ Primijenjen FPS titla: $optShort"
                                    }
                                    quickHudTick++
                                }
                            )
                        }
                    }
                },
                confirmButton = {
                    TextButton(onClick = { showFpsDialog = false }) {
                        Text("Zatvori", color = Color.Red)
                    }
                }
            )
        }
    }
}

private suspend fun resolveSupabaseItemForPlayback(
    identifier: String,
    streamUrl: String
): SupabaseCatalogItem? {
    val byId = SupabaseRepository.getCatalogItem(identifier)
    val byUrl = if (byId == null && streamUrl.isNotBlank()) {
        SupabaseRepository.findCatalogItemByStreamUrl(streamUrl)
    } else {
        null
    }
    val item = byId ?: byUrl ?: return null
    if (item.mediaType == "series" && item.episodes.isEmpty()) {
        val loadedEps = SupabaseRepository.loadSeriesEpisodes(item.archiveId)
        if (loadedEps.isNotEmpty()) {
            return item.copy(episodes = loadedEps)
        }
    }
    return item
}

private fun scoreVersionSmoothness(labelOrName: String, height: Int, sizeBytes: Long, isDeriv: Boolean): Long {
    val sizeMb = sizeBytes / (1024L * 1024L)
    var score = 0L

    score += when {
        height in 720..1080 -> 400L
        height >= 480 -> 260L
        height > 1080 -> 180L
        else -> 120L
    }

    if (sizeMb > 0L) {
        score += when {
            sizeMb in 300L..1450L -> 500L
            sizeMb in 150L..299L -> 250L
            sizeMb in 1451L..1950L -> 150L
            sizeMb > 1950L -> -350L
            else -> 0L
        }
    }

    if (isDeriv && sizeMb > 1600L) {
        score += 200L
    } else if (!isDeriv && sizeMb > 2200L) {
        score -= 250L
    }

    if (isAv1StreamOrName(labelOrName)) {
        score -= 550L
    }

    if (Regex("(?i)\\b(vhs|cam|ts|telesync|scr|screener)\\b").containsMatchIn(labelOrName)) {
        score -= 300L
    }

    return score
}

private fun extractArchiveItemId(identifier: String, directVideoUrl: String): String {
    if (identifier.startsWith("http")) {
        return identifier.substringAfter("archive.org/download/", "").substringBefore("/").ifBlank { identifier }
    }
    if (directVideoUrl.contains("archive.org/download/")) {
        return directVideoUrl.substringAfter("archive.org/download/").substringBefore("/").ifBlank {
            identifier.substringBefore(",tmdb-").trim()
        }
    }
    return identifier.substringBefore(",tmdb-").trim()
}

private fun extractTmdbNumericId(rawIdentifier: String, isSeries: Boolean, tmdbIdHint: Int): Pair<Int, Boolean> {
    if (tmdbIdHint > 0) {
        return tmdbIdHint to isSeries
    }
    val tvMatch = Regex("(?i)tmdb-tv-(\\d+)").find(rawIdentifier)
    if (tvMatch != null) {
        return (tvMatch.groupValues[1].toIntOrNull() ?: 0) to true
    }
    val movMatch = Regex("(?i)tmdb-(\\d+)").find(rawIdentifier)
    if (movMatch != null) {
        return (movMatch.groupValues[1].toIntOrNull() ?: 0) to isSeries
    }
    return 0 to isSeries
}

private fun resolveImdbAndTitleFromTmdbApi(tmdbId: Int, isSeries: Boolean): Triple<String, String, Int> {
    if (tmdbId <= 0) return Triple("", "", 0)
    return try {
        val apiKey = "8265bd1679663a7ea12ac168da84d2e8"
        val endpoint = if (isSeries) {
            "https://api.themoviedb.org/3/tv/$tmdbId?api_key=$apiKey&language=en-US&append_to_response=external_ids"
        } else {
            "https://api.themoviedb.org/3/movie/$tmdbId?api_key=$apiKey&language=en-US&append_to_response=external_ids"
        }
        val conn = URL(endpoint).openConnection() as HttpURLConnection
        conn.setRequestProperty("User-Agent", "Mozilla/5.0")
        conn.connectTimeout = 4000
        conn.readTimeout = 4500
        if (conn.responseCode != 200) return Triple("", "", 0)

        val root = JSONObject(conn.inputStream.bufferedReader().use { it.readText() })
        val rawImdb = root.optString("imdb_id").ifBlank {
            root.optJSONObject("external_ids")?.optString("imdb_id").orEmpty()
        }.trim()
        val validImdb = if (rawImdb.startsWith("tt")) rawImdb else ""

        val enTitle = if (isSeries) {
            root.optString("original_name").ifBlank { root.optString("name") }
        } else {
            root.optString("original_title").ifBlank { root.optString("title") }
        }.trim()

        val dateStr = if (isSeries) root.optString("first_air_date") else root.optString("release_date")
        val yr = Regex("(19\\d{2}|20\\d{2})").find(dateStr)?.groupValues?.get(1)?.toIntOrNull() ?: 0

        Triple(validImdb, cleanMovieTitleForSubtitleSearch(enTitle), yr)
    } catch (_: Exception) {
        Triple("", "", 0)
    }
}

private fun resolveImdbAndTitleFromWikidata(tmdbId: Int, isSeries: Boolean): Pair<String, String> {
    if (tmdbId <= 0) return "" to ""
    return try {
        val prop = if (isSeries) "P4983" else "P4947"
        val searchUrl = "https://www.wikidata.org/w/api.php?action=query&list=search&srsearch=haswbstatement:$prop=$tmdbId&format=json"
        val conn = URL(searchUrl).openConnection() as HttpURLConnection
        conn.setRequestProperty("User-Agent", "Mozilla/5.0")
        conn.connectTimeout = 5000
        conn.readTimeout = 5000
        if (conn.responseCode != 200) return "" to ""

        val hits = JSONObject(conn.inputStream.bufferedReader().use { it.readText() })
            .optJSONObject("query")
            ?.optJSONArray("search")
        val qid = hits?.optJSONObject(0)?.optString("title").orEmpty()
        if (!qid.startsWith("Q")) return "" to ""

        val entUrl = "https://www.wikidata.org/w/api.php?action=wbgetentities&ids=$qid&props=labels|claims&languages=en&format=json"
        val entConn = URL(entUrl).openConnection() as HttpURLConnection
        entConn.setRequestProperty("User-Agent", "Mozilla/5.0")
        entConn.connectTimeout = 5000
        entConn.readTimeout = 5000
        if (entConn.responseCode != 200) return "" to ""

        val entity = JSONObject(entConn.inputStream.bufferedReader().use { it.readText() })
            .optJSONObject("entities")
            ?.optJSONObject(qid) ?: return "" to ""

        val enLabel = entity.optJSONObject("labels")
            ?.optJSONObject("en")
            ?.optString("value")
            .orEmpty()

        val p345Arr = entity.optJSONObject("claims")?.optJSONArray("P345")
        val imdbId = p345Arr?.optJSONObject(0)
            ?.optJSONObject("mainsnak")
            ?.optJSONObject("datavalue")
            ?.optString("value")
            .orEmpty()

        val validImdb = if (imdbId.startsWith("tt")) imdbId else ""
        validImdb to cleanMovieTitleForSubtitleSearch(enLabel)
    } catch (_: Exception) {
        "" to ""
    }
}

private fun parseEpisodeContext(
    identifier: String,
    movieTitle: String,
    directVideoUrl: String,
    mediaTypeHint: String?
): ParsedEpisodeContext {
    val decodedUrl = try {
        URLDecoder.decode(directVideoUrl, "UTF-8")
    } catch (_: Exception) {
        directVideoUrl
    }

    val seRegex = Regex("(?i)\\bS(\\d{1,2})\\s*[-_.]?\\s*E(\\d{1,3})\\b")
    val xRegex = Regex("(?i)\\b(\\d{1,2})x(\\d{1,3})\\b")
    val partRegex = Regex("(?i)\\b(?:Part|Pt\\.?|Episode|Ep\\.?)\\s*0*(\\d{1,2})\\b")

    val seMatch = seRegex.find(movieTitle) ?: seRegex.find(decodedUrl)
    val xMatch = if (seMatch == null) (xRegex.find(movieTitle) ?: xRegex.find(decodedUrl)) else null
    val partMatch = if (seMatch == null && xMatch == null) (partRegex.find(movieTitle) ?: partRegex.find(decodedUrl)) else null

    val season = when {
        seMatch != null -> seMatch.groupValues[1].toIntOrNull() ?: 0
        xMatch != null -> xMatch.groupValues[1].toIntOrNull() ?: 0
        partMatch != null -> 1
        else -> 0
    }
    val episode = when {
        seMatch != null -> seMatch.groupValues[2].toIntOrNull() ?: 0
        xMatch != null -> xMatch.groupValues[2].toIntOrNull() ?: 0
        partMatch != null -> partMatch.groupValues[1].toIntOrNull() ?: 0
        else -> 0
    }

    val isSeries = mediaTypeHint == "series" ||
        identifier.startsWith("tmdb-tv-") ||
        (season > 0 && episode > 0)

    if (!isSeries) {
        return ParsedEpisodeContext(false, "", 0, 0, "")
    }

    val splitMatch = Regex("(?i)^(.*?)(?:\\s*[-–—]\\s*)?(?:\\bS\\d{1,2}\\s*[-_.]?\\s*E\\d{1,3}\\b|\\b\\d{1,2}x\\d{1,3}\\b|\\b(?:Part|Pt\\.?|Episode|Ep\\.?)\\s*\\d{1,2}\\b)(?:\\s*[-–—:]\\s*(.*))?$")
        .find(movieTitle.trim())

    val rawSeriesTitle = splitMatch?.groupValues?.getOrNull(1)?.trim().orEmpty()
    val rawEpTitle = splitMatch?.groupValues?.getOrNull(2)?.trim().orEmpty()

    val cleanSeries = cleanMovieTitleForSubtitleSearch(
        rawSeriesTitle.ifBlank {
            movieTitle.replace(Regex("(?i)\\b(S\\d{1,2}E\\d{1,3}|\\d{1,2}x\\d{1,3}|Part\\s*\\d+|Episode\\s*\\d+).*$"), "").trim()
        }
    )
    val cleanEp = cleanMovieTitleForSubtitleSearch(rawEpTitle)

    return ParsedEpisodeContext(
        isSeries = true,
        seriesTitle = cleanSeries,
        season = season,
        episode = episode,
        episodeTitle = cleanEp
    )
}

private fun fileMatchesEpisode(filename: String, season: Int, episode: Int): Boolean {
    if (season <= 0 || episode <= 0) return false
    val seMatch = Regex("(?i)\\bS(\\d{1,2})\\s*[-_.]?\\s*E(\\d{1,3})\\b").find(filename)
    if (seMatch != null) {
        return seMatch.groupValues[1].toIntOrNull() == season &&
            seMatch.groupValues[2].toIntOrNull() == episode
    }
    val xMatch = Regex("(?i)\\b(\\d{1,2})x(\\d{1,3})\\b").find(filename)
    if (xMatch != null) {
        return xMatch.groupValues[1].toIntOrNull() == season &&
            xMatch.groupValues[2].toIntOrNull() == episode
    }
    if (season == 1) {
        val partMatch = Regex("(?i)\\b(?:Part|Pt\\.?|Episode|Ep\\.?)\\s*0*(\\d{1,2})\\b").find(filename)
        if (partMatch != null) {
            return partMatch.groupValues[1].toIntOrNull() == episode
        }
    }
    return false
}

private fun urlsMatchArchiveFile(urlA: String, urlB: String): Boolean {
    if (urlA.isBlank() || urlB.isBlank()) return false
    if (urlA.equals(urlB, ignoreCase = true)) return true
    return try {
        val decA = URLDecoder.decode(urlA.substringAfter("archive.org/download/", urlA), "UTF-8").lowercase(Locale.ROOT)
        val decB = URLDecoder.decode(urlB.substringAfter("archive.org/download/", urlB), "UTF-8").lowercase(Locale.ROOT)
        decA == decB
    } catch (_: Exception) {
        false
    }
}

private fun classifyVersionLanguageRank(text: String): Int {
    val lower = text.lowercase(Locale.ROOT)
    val hasEnglishOrDual = Regex("\\b(eng|english|dual[\\s._-]?audio|multi[\\s._-]?audio|original)\\b").containsMatchIn(lower)
    if (hasEnglishOrDual) return 0

    val isForeignDub = Regex(
        "\\b(french|vff|vfq|truefrench|wawacity|zone[\\s._-]?telechargement|torrent9|cpasbien|" +
            "latino|audio[\\s._-]?latino|castellano|espanol|español|spanish|peliculasbluray|cinecalidad|" +
            "dublado|dublagem|doblado|doblaje|portugues|portuguese|" +
            "french[\\s._-]?dub|german[\\s._-]?dub|italian[\\s._-]?dub|russian[\\s._-]?dub|" +
            "ozvuchka|hindi|arabic|lektor[\\s._-]*pl|lektor[\\s._-]*polski|dubbing[\\s._-]*pl|polish[\\s._-]*dub|pldub|" +
            "staffel|german[\\s._-]*audio|deutsch[\\s._-]*dub)\\b"
    ).containsMatchIn(lower)
    return if (isForeignDub) 2 else 1
}

private fun formatFileSizeHuman(bytes: Long): String {
    if (bytes <= 0L) return ""
    val mb = bytes / (1024.0 * 1024.0)
    return if (mb >= 1024.0) {
        String.format(Locale.US, "%.2f GB", mb / 1024.0)
    } else {
        String.format(Locale.US, "%.0f MB", mb)
    }
}

private fun buildVersionDisplayLabel(
    filename: String,
    width: Int,
    height: Int,
    sizeBytes: Long,
    langRank: Int,
    extraTag: String = ""
): String {
    val decoded = try {
        URLDecoder.decode(filename, "UTF-8")
    } catch (_: Exception) {
        filename
    }
    val cleanName = decoded.substringAfterLast("/").substringBeforeLast(".")
        .replace(Regex("[._]+"), " ")
        .replace(Regex("\\s+"), " ")
        .trim()
        .take(42)
    val resTag = when {
        height >= 2000 || width >= 3800 -> "4K"
        height >= 1000 || width >= 1900 -> "1080p"
        height >= 700 || width >= 1260 -> "720p"
        height >= 460 -> "480p"
        else -> ""
    }
    val sizeTag = formatFileSizeHuman(sizeBytes)
    val langTag = when (langRank) {
        0 -> "ENG"
        2 -> "STRANI AUDIO"
        else -> ""
    }
    val codecTag = if (isAv1StreamOrName(filename) && !extraTag.contains("AV1", true)) "AV1" else ""
    val metaParts = listOf(langTag, resTag, sizeTag, codecTag, extraTag).filter { it.isNotBlank() }
    return if (metaParts.isNotEmpty()) {
        "$cleanName (${metaParts.joinToString(" • ")})"
    } else {
        cleanName
    }
}

private val SEQUEL_TOKEN_REGEX = Regex(
    "(?i)(?:\\b(?:part|pt|chapter|vol|volume|episode|ep|book|act)[\\s._-]*([2-9]|ii|iii|iv|v|vi|two|three|four|five)\\b|" +
        "(?<![a-zA-Z0-9])([2-9]|ii|iii|iv|v)(?=[\\s._)\\]-]|$))"
)

private fun extractSequelSignature(rawText: String): String {
    val cleaned = rawText
        .replace(Regex("\\b(19\\d{2}|20\\d{2})\\b"), " ")
        .replace(Regex("(?i)\\b(1080p|2160p|720p|480p|360p|4k|2k|h264|h265|x264|x265|hevc|av1|aac|ac3|dts|ddp5|5\\.1|2\\.0|mp4|mkv|avi|cd1|disc1|part1|pt1)\\b"), " ")
    val tokens = SEQUEL_TOKEN_REGEX.findAll(cleaned).map { m ->
        val rawTok = (m.groupValues[1].ifBlank { m.groupValues[2] }).lowercase(Locale.ROOT)
        when (rawTok) {
            "ii", "two" -> "2"
            "iii", "three" -> "3"
            "iv", "four" -> "4"
            "v", "five" -> "5"
            "vi" -> "6"
            else -> rawTok
        }
    }.filter { it != "1" }.toSet()
    return tokens.sorted().joinToString(",")
}

private fun normalizeRawStemWithoutDerivative(rawStem: String): String {
    return rawStem
        .replace(Regex("(?i)\\.ia$"), "")
        .replace(Regex("[._\\s-]+"), " ")
        .trim()
        .lowercase(Locale.ROOT)
}

private fun isCompatibleSameMovieFile(
    candidateFilename: String,
    targetYear: Int,
    targetSequelSig: String,
    targetTitleWords: Set<String>,
    currentFileStemTitle: String,
    strictTitleCheck: Boolean,
    currentRawStem: String = ""
): Boolean {
    val baseName = try {
        URLDecoder.decode(candidateFilename.substringAfterLast("/").substringBeforeLast("."), "UTF-8")
    } catch (_: Exception) {
        candidateFilename.substringAfterLast("/").substringBeforeLast(".")
    }

    // Isti osnovni naziv datoteke ili njezin .ia.mp4 derivat uvijek pripada istom filmu
    if (currentRawStem.isNotBlank()) {
        val normCandStem = normalizeRawStemWithoutDerivative(baseName)
        val normCurStem = normalizeRawStemWithoutDerivative(currentRawStem)
        if (normCandStem.isNotEmpty() && normCandStem == normCurStem) {
            return true
        }
    }

    val fileYears = Regex("\\b(19\\d{2}|20\\d{2})\\b").findAll(baseName)
        .mapNotNull { it.groupValues[1].toIntOrNull() }
        .toList()
    if (targetYear > 0 && fileYears.isNotEmpty()) {
        if (fileYears.none { abs(it - targetYear) <= 1 }) {
            return false
        }
    }

    val candSeqSig = extractSequelSignature(baseName)
    if (targetSequelSig != candSeqSig) {
        return false
    }

    if (strictTitleCheck) {
        val fileCleanTitle = cleanMovieTitleForSubtitleSearch(baseName)
        val effectiveTargetWords = if (currentFileStemTitle.length >= 3) {
            normalizeTitleWordsForMatch(currentFileStemTitle)
        } else {
            targetTitleWords
        }
        if (effectiveTargetWords.isEmpty() || fileCleanTitle.length < 3) {
            return false
        }
        val candWords = normalizeTitleWordsForMatch(fileCleanTitle)
        if (candWords.isEmpty()) return false
        if (!titlesMatchStrictly(effectiveTargetWords, fileCleanTitle) ||
            !titlesMatchStrictly(candWords, currentFileStemTitle.ifBlank { fileCleanTitle })
        ) {
            return false
        }
        if (currentFileStemTitle.length >= 3 &&
            !fileCleanTitle.equals(currentFileStemTitle, ignoreCase = true) &&
            candWords != effectiveTargetWords
        ) {
            return false
        }
    }
    return true
}

private suspend fun loadAllMovieVersions(
    cleanArchiveId: String,
    currentUrl: String,
    movieTitle: String,
    movieYear: String,
    expectedRuntimeMins: Int,
    episodeCtx: ParsedEpisodeContext,
    searchAlternativeItems: Boolean,
    sbItem: SupabaseCatalogItem? = null
): List<PlayerVersionOption> = withContext(Dispatchers.IO) {
    val collected = mutableListOf<PlayerVersionOption>()
    val seenUrls = mutableSetOf<String>()
    var detectedPrimaryRuntimeSecs = expectedRuntimeMins * 60

    fun addUniqueVersion(opt: PlayerVersionOption) {
        val normKey = try {
            URLDecoder.decode(opt.url.substringAfter("archive.org/download/", opt.url), "UTF-8").lowercase(Locale.ROOT)
        } catch (_: Exception) {
            opt.url.lowercase(Locale.ROOT)
        }
        if (seenUrls.add(normKey)) {
            collected.add(opt)
        }
    }

    if (sbItem != null) {
        if (sbItem.mediaType == "series") {
            val matchedEp = sbItem.episodes.firstOrNull { ep ->
                urlsMatchArchiveFile(ep.url, currentUrl) ||
                    (ep.fallbackUrl.isNotBlank() && urlsMatchArchiveFile(ep.fallbackUrl, currentUrl)) ||
                    (episodeCtx.season > 0 && episodeCtx.episode > 0 && ep.season == episodeCtx.season && ep.episode == episodeCtx.episode)
            }
            if (matchedEp != null) {
                if (matchedEp.url.isNotBlank()) {
                    val isMp4 = matchedEp.url.substringBefore("?").endsWith(".mp4", ignoreCase = true)
                    addUniqueVersion(
                        PlayerVersionOption(
                            label = buildVersionDisplayLabel(matchedEp.url, 0, 0, 0L, 0, if (isMp4) "MP4" else "1080p MKV"),
                            url = matchedEp.url,
                            languageRank = 0,
                            smoothnessScore = scoreVersionSmoothness(matchedEp.url, 0, 0L, isMp4) + if (isMp4) 430L else 480L
                        )
                    )
                }
                if (matchedEp.fallbackUrl.isNotBlank()) {
                    addUniqueVersion(
                        PlayerVersionOption(
                            label = buildVersionDisplayLabel(matchedEp.fallbackUrl, 0, 0, 0L, 0, "MP4 Kompatibilna"),
                            url = matchedEp.fallbackUrl,
                            languageRank = 0,
                            smoothnessScore = 520L
                        )
                    )
                }
            }
        } else if (sbItem.tmdbId > 0) {
            val sameTmdbRows = SupabaseRepository.getCatalogItemsByTmdb(sbItem.mediaType, sbItem.tmdbId).filter {
                it.streamUrl.isNotBlank()
            }
            for (row in sameTmdbRows) {
                val isMp4Row = row.archiveId.endsWith(",mp4", ignoreCase = true) ||
                    row.streamUrl.substringBefore("?").endsWith(".mp4", ignoreCase = true)
                val rank = classifyVersionLanguageRank("${row.archiveId} ${row.streamUrl}")
                addUniqueVersion(
                    PlayerVersionOption(
                        label = buildVersionDisplayLabel(row.streamUrl, 0, 0, 0L, rank, if (isMp4Row) "MP4" else "MKV"),
                        url = row.streamUrl,
                        languageRank = rank,
                        smoothnessScore = scoreVersionSmoothness(row.streamUrl, 0, 0L, isMp4Row) + if (isMp4Row) 420L else 460L
                    )
                )
            }
            if (collected.isNotEmpty()) {
                return@withContext collected.sortedWith(
                    compareBy<PlayerVersionOption> { it.languageRank }
                        .thenByDescending { it.smoothnessScore }
                )
            }
        }
    }

    val isShortCartoonItem = sbItem?.genres?.any {
        it.equals("Disney kratki crtići", ignoreCase = true) ||
            it.equals("Klasični crtići", ignoreCase = true) ||
            it.equals("Ex-Yu crtići", ignoreCase = true)
    } == true || (sbItem != null && sbItem.tmdbRuntime in 1..44) || (expectedRuntimeMins in 1..44)

    val rawCurrentFileStem = if (currentUrl.contains("archive.org/download/")) {
        try {
            URLDecoder.decode(currentUrl.substringAfterLast("/").substringBeforeLast("."), "UTF-8")
        } catch (_: Exception) {
            currentUrl.substringAfterLast("/").substringBeforeLast(".")
        }
    } else {
        ""
    }
    val currentFileStemTitle = if (rawCurrentFileStem.isNotBlank()) {
        cleanMovieTitleForSubtitleSearch(rawCurrentFileStem)
    } else {
        ""
    }

    val cleanLocalized = cleanMovieTitleForSubtitleSearch(
        if (episodeCtx.isSeries) {
            episodeCtx.seriesTitle
        } else if (isShortCartoonItem && currentFileStemTitle.length >= 3) {
            currentFileStemTitle
        } else {
            movieTitle
        }
    )
    val translatedEn = translateTitleToEnglish(cleanLocalized)
    val targetMovieWords = normalizeTitleWordsForMatch(
        if (isShortCartoonItem && currentFileStemTitle.length >= 3) currentFileStemTitle
        else translatedEn.ifBlank { cleanLocalized }
    )
    val effectiveTargetYear = (sbItem?.releaseYear?.takeIf { it > 0 } ?: movieYear.toIntOrNull() ?: 0)
    val targetSequelSig = extractSequelSignature(
        listOf(movieTitle, currentFileStemTitle).filter { it.isNotBlank() }.joinToString(" ")
    )
    val isUnpackedSubEntry = sbItem?.archiveId?.contains(",f", ignoreCase = true) == true ||
        sbItem?.archiveId?.contains(",tmdb-", ignoreCase = true) == true
    val isAuthorOrMultiCollection = isUnpackedSubEntry || Regex(
        "(?i)\\b(filmography|complete\\s+films|collection|anthology|trilogy|quadrilogy|pack|boxset|box\\s*set|cartoons|shorts|volumes|films\\s+culte|erotica)\\b"
    ).containsMatchIn("$cleanArchiveId $movieTitle")
    var detectedMultiMovieBundle = isAuthorOrMultiCollection

    if (cleanArchiveId.isNotBlank() && !cleanArchiveId.startsWith("http") && !cleanArchiveId.startsWith("tmdb-tv-")) {
        try {
            val metaJson = JSONObject(URL("https://archive.org/metadata/$cleanArchiveId").readText())
            val md = metaJson.optJSONObject("metadata")
            val itemMetaTitle = md?.opt("title")?.toString().orEmpty()
            val itemIsCollection = isAuthorOrMultiCollection ||
                Regex("(?i)\\b(filmography|complete\\s+films|collection|anthology|trilogy|quadrilogy|pack|boxset|box\\s*set|cartoons|shorts|volumes)\\b")
                    .containsMatchIn(itemMetaTitle)
            val itemLangBlob = "$cleanArchiveId $itemMetaTitle ${md?.opt("language")?.toString().orEmpty()}"

            val files = metaJson.optJSONArray("files")
            if (files != null) {
                var maxItemRuntimeSecs = detectedPrimaryRuntimeSecs
                val distinctFeatureStems = mutableSetOf<String>()
                val minBundleFileBytes = if (isShortCartoonItem) 20_000_000L else 250_000_000L
                for (i in 0 until files.length()) {
                    val f = files.optJSONObject(i) ?: continue
                    val name = f.optString("name")
                    val lower = name.lowercase(Locale.ROOT)
                    if (!lower.endsWith(".mp4") && !lower.endsWith(".mkv") && !lower.endsWith(".avi")) continue
                    if (UNWANTED_CLIP_REGEX.containsMatchIn(lower)) continue
                    val sizeB = f.optString("size").toLongOrNull() ?: 0L
                    if (sizeB >= minBundleFileBytes) {
                        val stem = lower.substringAfterLast("/").substringBeforeLast(".")
                            .replace(Regex("(?i)\\.(ia|1080p|720p|480p|x264|x265|bluray|webrip|dvdrip).*$"), "")
                            .trim()
                        if (stem.isNotEmpty()) distinctFeatureStems.add(stem)
                    }
                    val lSecs = f.optString("length").toDoubleOrNull()?.toInt() ?: 0
                    if (lSecs > maxItemRuntimeSecs) {
                        maxItemRuntimeSecs = lSecs
                    }
                }
                detectedMultiMovieBundle = itemIsCollection || (!episodeCtx.isSeries && distinctFeatureStems.size >= 2)

                if (maxItemRuntimeSecs > detectedPrimaryRuntimeSecs) {
                    detectedPrimaryRuntimeSecs = maxItemRuntimeSecs
                }
                val refRuntimeSecs = if (detectedMultiMovieBundle && expectedRuntimeMins > 0) {
                    expectedRuntimeMins * 60
                } else if (!detectedMultiMovieBundle) {
                    maxItemRuntimeSecs
                } else {
                    0
                }
                val minFeatureSecs = if (!episodeCtx.isSeries && !isShortCartoonItem && refRuntimeSecs >= 3600) {
                    (refRuntimeSecs * 0.90).toInt().coerceAtLeast(2700)
                } else {
                    0
                }
                val specialCutRegex = Regex(
                    "(?i)\\b(director'?s?\\s*cut|extended|redux|uncut|unrated|special\\s*edition|" +
                        "final\\s*cut|spicediver|workprint|assembly\\s*cut|open\\s*matte|tv\\s*cut|ultimate\\s*cut)\\b"
                )

                for (i in 0 until files.length()) {
                    val f = files.optJSONObject(i) ?: continue
                    val name = f.optString("name")
                    val lower = name.lowercase(Locale.ROOT)
                    if (!lower.endsWith(".mp4") && !lower.endsWith(".mkv") && !lower.endsWith(".avi")) continue
                    if (UNWANTED_CLIP_REGEX.containsMatchIn(lower)) continue

                    val sizeBytes = f.optString("size").toLongOrNull() ?: 0L
                    if (sizeBytes < (if (isShortCartoonItem) 10_000_000L else 25_000_000L)) continue

                    val encoded = name.split("/").joinToString("/") { part ->
                        URLEncoder.encode(part, "UTF-8").replace("+", "%20")
                    }
                    val streamUrl = "https://archive.org/download/$cleanArchiveId/$encoded"
                    val isCurrentFile = urlsMatchArchiveFile(streamUrl, currentUrl)

                    val lenSecs = f.optString("length").toDoubleOrNull()?.toInt() ?: 0
                    if (!isCurrentFile && !episodeCtx.isSeries && !isShortCartoonItem && refRuntimeSecs >= 3600 && lenSecs > 0) {
                        val isSpecialCut = specialCutRegex.containsMatchIn("$name $movieTitle")
                        val minAllowed = if (isSpecialCut) (refRuntimeSecs * 0.80).toInt() else minFeatureSecs
                        val maxAllowed = if (isSpecialCut) (refRuntimeSecs * 1.60).toInt() else (refRuntimeSecs * 1.10).toInt()
                        if (lenSecs < minAllowed || lenSecs > maxAllowed) {
                            continue
                        }
                    }

                    if (episodeCtx.isSeries) {
                        if (episodeCtx.season > 0 && episodeCtx.episode > 0) {
                            if (!fileMatchesEpisode(name, episodeCtx.season, episodeCtx.episode)) continue
                        } else if (!isCurrentFile) {
                            continue
                        }
                    } else if (!isCurrentFile) {
                        if (!isCompatibleSameMovieFile(
                                candidateFilename = name,
                                targetYear = effectiveTargetYear,
                                targetSequelSig = targetSequelSig,
                                targetTitleWords = targetMovieWords,
                                currentFileStemTitle = currentFileStemTitle,
                                strictTitleCheck = true,
                                currentRawStem = rawCurrentFileStem
                            )
                        ) {
                            continue
                        }
                    }

                    val width = f.optString("width").toDoubleOrNull()?.toInt() ?: 0
                    val height = f.optString("height").toDoubleOrNull()?.toInt() ?: 0
                    val isDeriv = lower.endsWith(".ia.mp4") || f.optString("source") == "derivative"
                    val langRank = classifyVersionLanguageRank("$itemLangBlob $name")
                    val label = buildVersionDisplayLabel(
                        filename = name,
                        width = width,
                        height = height,
                        sizeBytes = sizeBytes,
                        langRank = langRank,
                        extraTag = if (isDeriv) "IA" else ""
                    )
                    addUniqueVersion(
                        PlayerVersionOption(
                            label = label,
                            url = streamUrl,
                            languageRank = langRank,
                            sizeBytes = sizeBytes,
                            height = height,
                            width = width,
                            smoothnessScore = scoreVersionSmoothness(name, height, sizeBytes, isDeriv)
                        )
                    )
                }
            }
        } catch (_: Exception) {
        }
    }

    if (!detectedMultiMovieBundle && collected.isEmpty() && !episodeCtx.isSeries && !cleanArchiveId.startsWith("tmdb-tv-")) {
        try {
            for (q in ArchiveMetadataModule.fetchAvailableQualities(cleanArchiveId)) {
                if (UNWANTED_CLIP_REGEX.containsMatchIn("${q.label} ${q.url}")) continue
                addUniqueVersion(
                    PlayerVersionOption(
                        label = q.label,
                        url = q.url,
                        languageRank = classifyVersionLanguageRank("${q.label} ${q.url}"),
                        sizeBytes = q.sizeBytes,
                        height = q.height,
                        smoothnessScore = scoreVersionSmoothness("${q.label} ${q.url}", q.height, q.sizeBytes, q.url.contains(".ia.mp4", true))
                    )
                )
            }
        } catch (_: Exception) {
        }
    }

    if (currentUrl.isNotBlank() && collected.none { urlsMatchArchiveFile(it.url, currentUrl) }) {
        val rank = classifyVersionLanguageRank("$cleanArchiveId $currentUrl")
        addUniqueVersion(
            PlayerVersionOption(
                label = buildVersionDisplayLabel(currentUrl, 0, 0, 0L, rank, "Trenutna"),
                url = currentUrl,
                languageRank = rank,
                smoothnessScore = scoreVersionSmoothness(currentUrl, 0, 0L, false)
            )
        )
    }

    collected.sortedWith(
        compareBy<PlayerVersionOption> { it.languageRank }
            .thenByDescending { it.smoothnessScore }
    )
}

internal fun buildSubtitleDbKey(identifier: String, directVideoUrl: String): String {
    val sbItem = SupabaseRepository.getCatalogItem(identifier)
        ?: directVideoUrl.takeIf { it.isNotBlank() }?.let { SupabaseRepository.findCatalogItemByStreamUrl(it) }
    if (sbItem != null && sbItem.tmdbId > 0) {
        if (sbItem.mediaType == "series") {
            val decodedUrl = try { java.net.URLDecoder.decode(directVideoUrl, "UTF-8") } catch (_: Exception) { directVideoUrl }
            val seMatch = Regex("(?i)(?:^|[^a-zA-Z0-9])S(\\d{1,2})\\s*[-_.]?\\s*E(\\d{1,3})(?:[^a-zA-Z0-9]|$)").find(decodedUrl)
                ?: Regex("(?i)(?:^|[^a-zA-Z0-9])(\\d{1,2})x(\\d{1,3})(?:[^a-zA-Z0-9]|$)").find(decodedUrl)
            if (seMatch != null) {
                val s = seMatch.groupValues[1].toIntOrNull() ?: 1
                val e = seMatch.groupValues[2].toIntOrNull() ?: 1
                return String.format(Locale.US, "tmdb-tv-%d-S%02dE%02d", sbItem.tmdbId, s, e)
            }
        }
        return "tmdb-${sbItem.tmdbId}"
    }
    val tmdbSuffix = Regex("(?i),tmdb-(\\d+)").find(identifier)?.groupValues?.get(1)
    if (!tmdbSuffix.isNullOrBlank()) {
        return "tmdb-$tmdbSuffix"
    }
    if (directVideoUrl.contains("archive.org/download/")) {
        return directVideoUrl.substringAfter("archive.org/download/").substringBeforeLast(".")
    }
    if (identifier.startsWith("http")) {
        return identifier.substringAfter("archive.org/download/", identifier).substringBeforeLast(".")
    }
    return identifier.substringBefore(",tmdb-").trim()
}

private val CONCERT_DETECTION_RE = Regex(
    "(?i)(\\bin\\s+concert\\b|\\bconcert\\s+in\\b|\\bconcert\\s+at\\b|\\bconcert\\s+for\\b|" +
        "\\blive\\s+at\\b|\\blive\\s+in\\b|\\blive\\s+from\\b|\\blive\\s+on\\b|\\blive\\s+concert\\b|" +
        "\\bunplugged\\b|\\bworld\\s+tour\\b|\\bsymphony\\b|\\bphilharmonic\\b|\\bwoodstock\\b|" +
        "\\bwembley\\b|\\bglastonbury\\b|\\blive\\s+aid\\b|\\bmontreux\\b|\\bkoncert\\b)"
)

private fun isConcertTitleOrId(identifier: String, title: String): Boolean {
    val cleanId = identifier.substringAfterLast("/").replace(Regex("[._-]+"), " ")
    return CONCERT_DETECTION_RE.containsMatchIn(title) || CONCERT_DETECTION_RE.containsMatchIn(cleanId)
}

private suspend fun fetchArchiveVideoFps(archiveId: String, directVideoUrl: String = ""): Float = withContext(Dispatchers.IO) {
    if (archiveId.isBlank()) return@withContext 0f
    try {
        val targetFile = if (directVideoUrl.contains("archive.org/download/")) {
            URLDecoder.decode(directVideoUrl.substringAfterLast("/"), "UTF-8").lowercase(Locale.ROOT)
        } else {
            ""
        }
        val metaJson = JSONObject(URL("https://archive.org/metadata/$archiveId").readText())
        val files = metaJson.optJSONArray("files") ?: return@withContext 0f
        var bestFps = 0f
        var bestSize = 0L
        for (i in 0 until files.length()) {
            val f = files.optJSONObject(i) ?: continue
            val name = f.optString("name").lowercase(Locale.ROOT)
            if (!name.endsWith(".mp4") && !name.endsWith(".mkv") && !name.endsWith(".avi")) continue
            val fps = f.optString("fps").toFloatOrNull() ?: 0f
            if (fps !in 15f..120f) continue
            if (targetFile.isNotEmpty() && name.endsWith(targetFile)) {
                return@withContext fps
            }
            val size = f.optString("size").toLongOrNull() ?: 0L
            if (size >= bestSize) {
                bestSize = size
                bestFps = fps
            }
        }
        bestFps
    } catch (_: Exception) {
        0f
    }
}

private fun extractFpsFromText(text: String): Float {
    if (text.isBlank()) return 0f
    val bracketMatch = Regex("\\[(\\d{2}(?:\\.\\d+)?)\\s*fps\\]", RegexOption.IGNORE_CASE).find(text)
    if (bracketMatch != null) {
        val v = bracketMatch.groupValues[1].toFloatOrNull() ?: 0f
        if (v in 15f..120f) return v
    }
    val lower = text.lowercase()
    return when {
        Regex("23[.,]976|23[.,]98").containsMatchIn(lower) -> 23.976f
        Regex("\\b24(?:[.,]000?)?\\s*fps\\b|\\b24p\\b").containsMatchIn(lower) -> 24.0f
        Regex("\\b25(?:[.,]000?)?\\s*fps\\b|\\b25p\\b|\\bpal\\b").containsMatchIn(lower) -> 25.0f
        Regex("29[.,]97(?:0)?|\\bntsc\\b").containsMatchIn(lower) -> 29.97f
        Regex("\\b30(?:[.,]000?)?\\s*fps\\b").containsMatchIn(lower) -> 30.0f
        Regex("\\b50(?:[.,]000?)?\\s*fps\\b").containsMatchIn(lower) -> 50.0f
        Regex("59[.,]94").containsMatchIn(lower) -> 59.94f
        Regex("\\b60(?:[.,]000?)?\\s*fps\\b").containsMatchIn(lower) -> 60.0f
        else -> 0f
    }
}

private fun normalizeRuntimeFps(fps: Float): Float {
    if (fps <= 0f) return 0f
    return when {
        abs(fps - 23.976f) < 0.15f || abs(fps - 29.97f) < 0.15f || abs(fps - 59.94f) < 0.2f -> 23.976f
        abs(fps - 24.0f) < 0.15f || abs(fps - 30.0f) < 0.15f || abs(fps - 60.0f) < 0.2f -> 24.0f
        abs(fps - 25.0f) < 0.15f || abs(fps - 50.0f) < 0.2f -> 25.0f
        else -> fps
    }
}

private fun formatFpsShort(fps: Float): String {
    if (fps <= 0f) return ""
    return when {
        abs(fps - 23.976f) < 0.05f -> "23.98"
        abs(fps - 29.97f) < 0.05f -> "29.97"
        abs(fps % 1f) < 0.05f -> fps.toInt().toString()
        else -> String.format(Locale.US, "%.2f", fps)
    }
}

private fun applyManualSubtitleFpsRatio(
    cues: List<SrtCue>,
    ratio: Float,
    label: String
): Pair<List<SrtCue>, String> {
    if (cues.isEmpty() || label.isBlank() || abs(ratio - 1.0f) < 0.0001f) {
        return cues to ""
    }
    val factor = ratio.toDouble()
    val scaled = cues.map { cue ->
        val newStart = (cue.startMs * factor).toLong().coerceAtLeast(0L)
        val rawEnd = (cue.endMs * factor).toLong()
        val newEnd = rawEnd.coerceAtLeast(newStart + 350L)
        cue.copy(startMs = newStart, endMs = newEnd)
    }
    return scaled to label
}

private suspend fun fetchSubtitleFromSupabase(archiveId: String): Pair<String, List<SrtCue>>? = withContext(Dispatchers.IO) {
    try {
        val encodedId = URLEncoder.encode(archiveId, "UTF-8")
        val url = URL("$SUBTITLES_SUPABASE_URL/movie_subtitles?select=source_filename,cues_json&archive_id=eq.$encodedId&limit=1")
        val conn = url.openConnection() as HttpURLConnection
        conn.requestMethod = "GET"
        conn.setRequestProperty("apikey", SUBTITLES_SUPABASE_KEY)
        if (!SUBTITLES_SUPABASE_KEY.startsWith("sb_")) {
            conn.setRequestProperty("Authorization", "Bearer $SUBTITLES_SUPABASE_KEY")
        }
        conn.setRequestProperty("Accept", "application/json")
        conn.connectTimeout = 6000
        conn.readTimeout = 8000
        if (conn.responseCode == 200) {
            val body = conn.inputStream.bufferedReader().use { it.readText() }
            val arr = JSONArray(body)
            if (arr.length() > 0) {
                val obj = arr.getJSONObject(0)
                val sourceName = obj.optString("source_filename", "HR").ifBlank { "HR" }
                val cuesArr = obj.optJSONArray("cues_json")
                    ?: obj.optString("cues_json").takeIf { it.startsWith("[") }?.let { JSONArray(it) }
                if (cuesArr != null) {
                    val cues = jsonArrayToCues(cuesArr)
                    if (cues.isNotEmpty()) {
                        return@withContext sourceName to cues
                    }
                }
            }
        }
        null
    } catch (_: Exception) {
        null
    }
}

private suspend fun saveSubtitleToSupabase(
    archiveId: String,
    sourceFilename: String,
    cues: List<SrtCue>
): Boolean = withContext(Dispatchers.IO) {
    if (archiveId.isBlank() || cues.isEmpty()) return@withContext false
    try {
        val payload = JSONObject().apply {
            put("archive_id", archiveId)
            put("source_filename", sourceFilename.take(180))
            put("cues_json", cuesToJsonArray(cues))
        }
        val bodyBytes = payload.toString().toByteArray(Charsets.UTF_8)

        val url = URL("$SUBTITLES_SUPABASE_URL/movie_subtitles?on_conflict=archive_id")
        val conn = url.openConnection() as HttpURLConnection
        conn.requestMethod = "POST"
        conn.doOutput = true
        conn.setRequestProperty("apikey", SUBTITLES_SUPABASE_KEY)
        if (!SUBTITLES_SUPABASE_KEY.startsWith("sb_")) {
            conn.setRequestProperty("Authorization", "Bearer $SUBTITLES_SUPABASE_KEY")
        }
        conn.setRequestProperty("Content-Type", "application/json")
        conn.setRequestProperty("Prefer", "resolution=merge-duplicates,return=minimal")
        conn.connectTimeout = 8000
        conn.readTimeout = 10000
        conn.outputStream.use { it.write(bodyBytes) }
        val code = conn.responseCode
        code in 200..299
    } catch (_: Exception) {
        false
    }
}

private fun cuesToJsonArray(cues: List<SrtCue>): JSONArray {
    val arr = JSONArray()
    for (c in cues) {
        val obj = JSONObject()
        obj.put("s", c.startMs)
        obj.put("e", c.endMs)
        obj.put("t", c.text)
        arr.put(obj)
    }
    return arr
}

private fun jsonArrayToCues(arr: JSONArray): List<SrtCue> {
    val list = ArrayList<SrtCue>(arr.length())
    for (i in 0 until arr.length()) {
        val obj = arr.optJSONObject(i) ?: continue
        val text = obj.optString("t")
        if (text.isNotEmpty()) {
            list.add(
                SrtCue(
                    startMs = obj.optLong("s"),
                    endMs = obj.optLong("e"),
                    text = text
                )
            )
        }
    }
    return list
}

private fun readCachedTranslatedCues(cacheFile: File): Pair<List<SrtCue>, Float>? {
    return try {
        if (!cacheFile.exists() || cacheFile.length() < 10L) return null
        val raw = cacheFile.readText(Charsets.UTF_8).trim()
        if (raw.startsWith("{")) {
            val root = JSONObject(raw)
            val fps = root.optDouble("fps", 0.0).toFloat()
            val arr = root.optJSONArray("cues") ?: return null
            jsonArrayToCues(arr) to fps
        } else {
            jsonArrayToCues(JSONArray(raw)) to 0f
        }
    } catch (_: Exception) {
        null
    }
}

private fun writeCachedTranslatedCues(cacheFile: File, cues: List<SrtCue>, fps: Float = 0f) {
    try {
        val root = JSONObject().apply {
            put("fps", fps.toDouble())
            put("cues", cuesToJsonArray(cues))
        }
        cacheFile.writeText(root.toString(), Charsets.UTF_8)
    } catch (_: Exception) {
    }
}

private fun pickBestSubtitleOption(
    subs: List<PlayerSubtitleOption>,
    targetVideoFps: Float
): PlayerSubtitleOption {
    val normVideoFps = normalizeRuntimeFps(targetVideoFps)

    fun languageTier(sub: PlayerSubtitleOption): Int {
        val lang = sub.language.uppercase()
        val fname = sub.fileName.lowercase()
        return when {
            lang == "HRV" || lang == "HR" || Regex("(?i)\\b(hr|hrv|cro|croatian)\\b").containsMatchIn(fname) -> 0
            lang == "SRP" || lang == "BOS" || lang == "SR" || lang == "BS" ||
                Regex("(?i)\\b(sr|srp|serbian|bos|bosnian)\\b").containsMatchIn(fname) -> 1
            lang == "ARCHIVE" -> 2
            lang == "ENG" || lang == "EN" -> 3
            else -> 4
        }
    }

    fun formatTier(sub: PlayerSubtitleOption): Int {
        val lowerName = sub.fileName.lowercase(Locale.ROOT)
        val lowerUrl = sub.downloadUrl.substringBefore("?").lowercase(Locale.ROOT)
        return when {
            lowerName.endsWith(".srt") || lowerName.endsWith(".vtt") || lowerUrl.endsWith(".srt") || lowerUrl.endsWith(".vtt") -> 0
            lowerName.endsWith(".sub") || lowerName.endsWith(".txt") -> 1
            else -> 2
        }
    }

    fun fpsMatchScore(sub: PlayerSubtitleOption): Int {
        val normSubFps = normalizeRuntimeFps(sub.fps)
        if (normVideoFps <= 0f) {
            return if (normSubFps > 0f) 500 else 300
        }
        if (normSubFps <= 0f) return 400
        return when {
            abs(normSubFps - normVideoFps) < 0.15f -> 1000
            abs(normSubFps - normVideoFps) < 0.5f -> 850
            else -> 200
        }
    }

    return subs.minWithOrNull(
        compareBy<PlayerSubtitleOption> { languageTier(it) }
            .thenBy { formatTier(it) }
            .thenByDescending { fpsMatchScore(it) }
            .thenByDescending { it.downloads }
    ) ?: subs.first()
}

private fun isCroatianOrRegionalSubtitle(sub: PlayerSubtitleOption, cues: List<SrtCue>): Boolean {
    val lang = sub.language.uppercase()
    if (lang in setOf("HRV", "SRP", "BOS", "HR", "SR", "BS")) return true
    val fname = sub.fileName.lowercase()
    if (Regex("(?i)\\b(hr|hrv|cro|croatian|sr|srp|serbian|bos|bosnian)\\b").containsMatchIn(fname)) {
        return true
    }
    val sample = cues.take(20).joinToString(" ") { it.text }.lowercase()
    if (Regex("[čćžšđ]").containsMatchIn(sample)) return true
    val regionalMarkers = listOf(" sam ", " nije ", " kako ", " ovdje ", " zašto ", " dobro ", " molim ", " hvala ")
    return regionalMarkers.count { sample.contains(it) } >= 2
}

private suspend fun translateCuesToCroatian(
    cues: List<SrtCue>,
    cacheFile: File,
    sourceFps: Float = 0f,
    onFirstChunkReady: ((List<SrtCue>) -> Unit)? = null
): List<SrtCue> = withContext(Dispatchers.IO) {
    if (cues.isEmpty()) return@withContext emptyList()
    val translatedTexts = MutableList(cues.size) { cues[it].text }
    val batches = cues.indices.chunked(18)
    val priorityBatches = batches.take(3)
    val remainingBatches = batches.drop(3)
    val semaphore = Semaphore(6)
    val markerRegex = Regex("\\[\\s*\\[\\s*(\\d+)\\s*\\]\\s*\\]\\s*([\\s\\S]*?)(?=\\[\\s*\\[\\s*\\d+\\s*\\]\\s*\\]|$)")

    suspend fun translateBatch(indices: List<Int>) {
        semaphore.withPermit {
            val payload = indices.joinToString("\n") { idx ->
                val cleanLine = cues[idx].text.replace("\n", " ").trim()
                "[[$idx]] $cleanLine"
            }
            val translatedBatch = requestGoogleTranslateBatch(payload)
            if (translatedBatch.isNotBlank()) {
                for (match in markerRegex.findAll(translatedBatch)) {
                    val idx = match.groupValues[1].toIntOrNull()
                    val text = match.groupValues[2].trim()
                    if (idx != null && idx in translatedTexts.indices && text.isNotEmpty()) {
                        translatedTexts[idx] = text
                    }
                }
            }
        }
    }

    coroutineScope {
        priorityBatches.map { b -> async { translateBatch(b) } }.awaitAll()
    }
    if (onFirstChunkReady != null) {
        val partialSnapshot = cues.mapIndexed { index, cue -> cue.copy(text = translatedTexts[index]) }
        withContext(Dispatchers.Main) {
            onFirstChunkReady(partialSnapshot)
        }
    }

    if (remainingBatches.isNotEmpty()) {
        coroutineScope {
            remainingBatches.map { b -> async { translateBatch(b) } }.awaitAll()
        }
    }

    val result = cues.mapIndexed { index, cue ->
        cue.copy(text = translatedTexts[index])
    }

    writeCachedTranslatedCues(cacheFile, result, sourceFps)
    result
}

private fun requestGoogleTranslateBatch(text: String): String {
    return try {
        val encoded = URLEncoder.encode(text, "UTF-8")
        val urlStr = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=hr&dt=t&q=$encoded"
        val conn = URL(urlStr).openConnection() as HttpURLConnection
        conn.setRequestProperty("User-Agent", "Mozilla/5.0")
        conn.connectTimeout = 7000
        conn.readTimeout = 8000
        if (conn.responseCode != 200) return ""
        val response = conn.inputStream.bufferedReader().use { it.readText() }
        val jsonArray = JSONArray(response)
        val parts = jsonArray.getJSONArray(0)
        val sb = StringBuilder()
        for (i in 0 until parts.length()) {
            val part = parts.optJSONArray(i)?.optString(0) ?: ""
            sb.append(part)
        }
        sb.toString()
    } catch (_: Exception) {
        ""
    }
}

private suspend fun findCompatibleMp4Fallback(
    failedUrl: String,
    titleHint: String,
    excludedUrls: Set<String> = emptySet()
): String? = withContext(Dispatchers.IO) {
    try {
        val afterDownload = failedUrl.substringAfter("archive.org/download/", "")
        val itemId = afterDownload.substringBefore("/")
        if (itemId.isBlank()) return@withContext null

        val metaJson = JSONObject(URL("https://archive.org/metadata/$itemId").readText())
        if (metaJson.optBoolean("is_dark", false) || metaJson.optBoolean("is_restricted", false)) {
            return@withContext null
        }
        val files = metaJson.optJSONArray("files") ?: return@withContext null

        val failedStem = failedUrl.substringAfterLast("/").substringBeforeLast(".")
            .replace("%20", " ").lowercase()
        val cleanHint = titleHint.replace(Regex("\\(\\d{4}\\)"), "").trim().lowercase()

        var bestMp4Url: String? = null
        var bestScore = Long.MIN_VALUE

        for (i in 0 until files.length()) {
            val f = files.optJSONObject(i) ?: continue
            val name = f.optString("name")
            if (!name.endsWith(".mp4", ignoreCase = true)) continue
            if (UNWANTED_CLIP_REGEX.containsMatchIn(name)) continue
            if (isAv1StreamOrName(name)) continue
            val size = f.optString("size").toLongOrNull() ?: 0L
            if (size < 20_000_000L) continue

            val lower = name.lowercase()
            val height = f.optString("height").toIntOrNull() ?: 0
            val isDeriv = lower.endsWith(".ia.mp4") || f.optString("source").equals("derivative", ignoreCase = true)
            var score = scoreVersionSmoothness(name, height, size, isDeriv)
            if (failedStem.isNotBlank() && lower.contains(failedStem.take(18))) score += 200L
            if (cleanHint.length >= 4 && lower.contains(cleanHint)) score += 100L

            val encoded = name.split("/").joinToString("/") { part ->
                URLEncoder.encode(part, "UTF-8").replace("+", "%20")
            }
            val candidateUrl = "https://archive.org/download/$itemId/$encoded"
            if (excludedUrls.any { urlsMatchArchiveFile(it, candidateUrl) }) continue

            if (score > bestScore) {
                bestScore = score
                bestMp4Url = candidateUrl
            }
        }
        bestMp4Url
    } catch (_: Exception) {
        null
    }
}

private fun formatAudioTrackLabel(languageCode: String?, rawLabel: String?, trackNumber: Int): String {
    val code = languageCode?.trim()?.lowercase() ?: ""
    val friendlyLang = when (code) {
        "en", "eng" -> "Engleski"
        "hr", "hrv" -> "Hrvatski"
        "sr", "srp" -> "Srpski"
        "bs", "bos" -> "Bosanski"
        "pt", "por" -> "Portugalski"
        "es", "spa" -> "Španjolski"
        "fr", "fra", "fre" -> "Francuski"
        "de", "deu", "ger" -> "Njemački"
        "it", "ita" -> "Italijanski"
        "ru", "rus" -> "Ruski"
        "ja", "jpn" -> "Japanski"
        "ko", "kor" -> "Korejski"
        "", "und" -> "Nepoznati jezik"
        else -> Locale(code).getDisplayLanguage(Locale("hr")).replaceFirstChar { it.uppercase() }
    }
    val extra = rawLabel?.trim()?.takeIf { it.isNotBlank() && !it.equals(friendlyLang, ignoreCase = true) }
    return if (extra != null) {
        "Traka $trackNumber: $friendlyLang ($extra)"
    } else {
        "Traka $trackNumber: $friendlyLang"
    }
}

@Composable
private fun PlayerChipButton(
    label: String,
    isHighlighted: Boolean = false,
    modifier: Modifier = Modifier,
    onClick: () -> Unit
) {
    val interactionSource = remember { MutableInteractionSource() }
    val isFocused by interactionSource.collectIsFocusedAsState()

    Box(
        modifier = modifier
            .background(
                color = when {
                    isFocused -> Color.Red
                    isHighlighted -> Color(0xFFB71C1C)
                    else -> Color.Black.copy(alpha = 0.7f)
                },
                shape = RoundedCornerShape(7.dp)
            )
            .border(
                width = if (isFocused) 2.5.dp else 1.2.dp,
                color = if (isFocused) Color.White else Color.Gray,
                shape = RoundedCornerShape(7.dp)
            )
            .clickable(interactionSource = interactionSource, indication = null) { onClick() }
            .padding(horizontal = 9.dp, vertical = 5.dp),
        contentAlignment = Alignment.Center
    ) {
        Text(
            text = label,
            color = Color.White,
            fontSize = 11.sp,
            fontWeight = FontWeight.Bold,
            maxLines = 1
        )
    }
}

@Composable
private fun PlayerFocusableIconButton(
    onClick: () -> Unit,
    contentDescription: String,
    sizeDp: Int = 46,
    isPrimary: Boolean = false,
    modifier: Modifier = Modifier,
    content: @Composable () -> Unit
) {
    val interactionSource = remember { MutableInteractionSource() }
    val isFocused by interactionSource.collectIsFocusedAsState()

    Box(
        modifier = modifier
            .size(sizeDp.dp)
            .background(
                color = when {
                    isPrimary -> Color.White
                    isFocused -> Color.Red
                    else -> Color.Black.copy(alpha = 0.55f)
                },
                shape = CircleShape
            )
            .border(
                width = if (isFocused) 3.5.dp else 1.5.dp,
                color = if (isFocused) Color.White else Color.Gray.copy(alpha = 0.7f),
                shape = CircleShape
            )
            .clickable(interactionSource = interactionSource, indication = null) { onClick() },
        contentAlignment = Alignment.Center
    ) {
        content()
    }
}

@Composable
private fun DialogFocusableRow(
    label: String,
    isSelected: Boolean,
    onClick: () -> Unit
) {
    val interactionSource = remember { MutableInteractionSource() }
    val isFocused by interactionSource.collectIsFocusedAsState()

    Box(
        modifier = Modifier
            .fillMaxWidth()
            .background(
                color = when {
                    isFocused -> Color.Red
                    isSelected -> Color(0xFF2E2E2E)
                    else -> Color(0xFF222222)
                },
                shape = RoundedCornerShape(8.dp)
            )
            .border(
                width = if (isFocused) 2.5.dp else 1.dp,
                color = if (isFocused) Color.White else Color.DarkGray,
                shape = RoundedCornerShape(8.dp)
            )
            .clickable(interactionSource = interactionSource, indication = null) { onClick() }
            .padding(horizontal = 12.dp, vertical = 10.dp)
    ) {
        Text(
            text = label,
            color = Color.White,
            fontWeight = if (isSelected || isFocused) FontWeight.Bold else FontWeight.Normal,
            fontSize = 14.sp
        )
    }
}

private fun cleanMovieTitleForSubtitleSearch(raw: String): String {
    return raw
        .replace(Regex("\\[[^\\]]*\\]"), " ")
        .replace(Regex("\\(\\s*(19\\d{2}|20\\d{2})\\s*\\)"), " ")
        .replace(
            Regex(
                "\\(\\s*(?:the\\s+complete\\s+novel|complete\\s+novel|director'?s?\\s*cut|theatrical\\s*cut|theatrical|" +
                    "extended\\s*cut|extended|final\\s*cut|workprint|unrated|uncut|tv\\s*cut|us\\s*cut|eu\\s*cut|uk\\s*cut|" +
                    "restored|remastered|colorized|part\\s*\\d+|pt\\.?\\s*\\d+|cd\\s*\\d+|disc\\s*\\d+|verzija\\s*\\d+|cut)\\s*\\)",
                RegexOption.IGNORE_CASE
            ),
            " "
        )
        .replace(Regex("(?i)\\b(S\\d{1,2}\\s*[-_.]?\\s*E\\d{1,3}|\\d{1,2}x\\d{1,3}|Season\\s*\\d{1,2}|Complete\\s+Series)\\b.*$"), " ")
        .replace(Regex("\\b(1080p|720p|480p|2160p|4k|bluray|blu-ray|bdrip|brrip|webrip|web-dl|dvdrip|hdrip|x264|x265|hevc|aac|ac3|mp4|mkv|avi|widescreen|fullscreen|remastered|full movie|lektor|pl|dubbed)\\b", RegexOption.IGNORE_CASE), " ")
        .replace(Regex("\\b(19\\d{2}|20\\d{2})\\b\\s*$"), " ")
        .replace(Regex("[._]+"), " ")
        .replace(Regex("^\\s*\\d{1,3}\\s*[.\\-)\\]]+\\s*"), "")
        .replace(Regex("^\\s*[12]\\s+(?=[A-ZČĆŽŠĐ])"), "")
        .replace(Regex("\\s+"), " ")
        .trim()
}

private fun normalizeTitleWordsForMatch(title: String): Set<String> {
    val stopWords = setOf("the", "a", "an", "of", "and", "in", "on", "to", "for")
    return title.lowercase(Locale.ROOT)
        .replace(Regex("[^\\p{L}\\p{N}\\s]"), " ")
        .split(Regex("\\s+"))
        .filter { it.length >= 2 && it !in stopWords }
        .toSet()
}

private fun titlesMatchStrictly(queryWords: Set<String>, candidateTitle: String): Boolean {
    if (queryWords.isEmpty()) return false
    val candWords = normalizeTitleWordsForMatch(candidateTitle)
    if (candWords.isEmpty()) return false
    val overlap = queryWords.count { qw ->
        qw in candWords ||
            (qw.length >= 4 && qw.endsWith("s") && qw.dropLast(1) in candWords) ||
            candWords.any { cw -> cw.length >= 4 && cw.endsWith("s") && cw.dropLast(1) == qw }
    }
    if (queryWords.size == 1) {
        return overlap == 1 && candWords.size <= 2
    }
    return overlap * 100 >= queryWords.size * 60
}

private fun translateTitleToEnglish(croatianTitle: String): String {
    if (croatianTitle.isBlank()) return ""
    return try {
        val encoded = URLEncoder.encode(croatianTitle, "UTF-8")
        val urlStr = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=hr&tl=en&dt=t&q=$encoded"
        val conn = URL(urlStr).openConnection() as HttpURLConnection
        conn.setRequestProperty("User-Agent", "Mozilla/5.0")
        conn.connectTimeout = 5000
        conn.readTimeout = 5000
        if (conn.responseCode != 200) return ""
        val response = conn.inputStream.bufferedReader().use { it.readText() }
        val parts = JSONArray(response).getJSONArray(0)
        val sb = StringBuilder()
        for (i in 0 until parts.length()) {
            sb.append(parts.optJSONArray(i)?.optString(0) ?: "")
        }
        cleanMovieTitleForSubtitleSearch(sb.toString())
    } catch (_: Exception) {
        ""
    }
}

private fun resolveImdbIdAndEnglishTitle(
    englishQueries: List<String>,
    localizedQuery: String,
    targetYear: Int,
    isSeries: Boolean = false
): Pair<String, String> {
    var resolvedImdbId = ""
    var resolvedEnglishTitle = ""

    val orderedQueries = (englishQueries.map { it to true } + listOf(localizedQuery to false))
        .filter { it.first.length >= 2 }
        .distinctBy { it.first.lowercase(Locale.ROOT) }

    val allowedQids = if (isSeries) {
        setOf("tvseries", "tvminiseries", "tvspecial", "series")
    } else {
        setOf("feature", "movie", "tvmovie", "video")
    }

    for ((rawQuery, isEnglishCandidate) in orderedQueries) {
        val cleanQuery = cleanMovieTitleForSubtitleSearch(rawQuery)
        if (cleanQuery.length < 2) continue
        val queryWords = normalizeTitleWordsForMatch(cleanQuery)

        try {
            val slug = cleanQuery.lowercase(Locale.ROOT)
                .replace(Regex("\\s+"), "_")
                .replace(Regex("[^\\p{L}\\p{N}_]"), "")
            if (slug.isNotBlank()) {
                val firstChar = slug.first().takeIf { it in 'a'..'z' } ?: 'x'
                val encodedSlug = URLEncoder.encode(slug, "UTF-8")
                val conn = URL("https://v3.sg.media-imdb.com/suggestion/$firstChar/$encodedSlug.json")
                    .openConnection() as HttpURLConnection
                conn.setRequestProperty("User-Agent", "Mozilla/5.0")
                conn.connectTimeout = 5000
                conn.readTimeout = 5000
                if (conn.responseCode == 200) {
                    val body = conn.inputStream.bufferedReader().use { it.readText() }
                    val dArr = JSONObject(body).optJSONArray("d")
                    if (dArr != null) {
                        var bestScore = Int.MIN_VALUE
                        for (i in 0 until dArr.length()) {
                            val item = dArr.optJSONObject(i) ?: continue
                            val id = item.optString("id")
                            if (!id.startsWith("tt")) continue
                            val qid = item.optString("qid").lowercase()
                            if (qid !in allowedQids) continue

                            val label = item.optString("l")
                            if (isEnglishCandidate && !titlesMatchStrictly(queryWords, label)) {
                                continue
                            }

                            val y = item.optInt("y", 0)
                            if (targetYear > 0 && y > 0 && abs(y - targetYear) > 2) continue

                            val rank = item.optInt("rank", 999999)
                            var score = 0
                            if (qid == "feature" || qid == "tvseries" || qid == "tvminiseries") score += 450
                            else score += 200

                            if (targetYear > 0 && y > 0) {
                                val diff = abs(y - targetYear)
                                if (diff == 0) score += 600
                                else if (diff == 1) score += 300
                            }
                            if (label.equals(cleanQuery, ignoreCase = true)) score += 400
                            else if (queryWords.isNotEmpty() && normalizeTitleWordsForMatch(label).containsAll(queryWords)) score += 220

                            score -= (rank.coerceAtMost(500000) / 1500)

                            if (score > bestScore) {
                                bestScore = score
                                resolvedImdbId = id
                                if (label.isNotBlank()) resolvedEnglishTitle = label
                            }
                        }
                    }
                }
            }
        } catch (_: Exception) {
        }

        if (resolvedImdbId.isNotBlank()) break

        try {
            val catalogType = if (isSeries) "series" else "movie"
            val encodedQ = URLEncoder.encode(cleanQuery, "UTF-8").replace("+", "%20")
            val conn = URL("https://v3-cinemeta.strem.io/catalog/$catalogType/top/search=$encodedQ.json")
                .openConnection() as HttpURLConnection
            conn.setRequestProperty("User-Agent", "Mozilla/5.0")
            conn.connectTimeout = 5000
            conn.readTimeout = 5000
            if (conn.responseCode == 200) {
                val metas = JSONObject(conn.inputStream.bufferedReader().use { it.readText() }).optJSONArray("metas")
                if (metas != null) {
                    for (i in 0 until metas.length().coerceAtMost(6)) {
                        val m = metas.optJSONObject(i) ?: continue
                        val imdb = m.optString("imdb_id").ifBlank { m.optString("id") }
                        if (!imdb.startsWith("tt")) continue
                        val name = m.optString("name")
                        if (isEnglishCandidate && !titlesMatchStrictly(queryWords, name)) {
                            continue
                        }
                        val relYear = Regex("(19\\d{2}|20\\d{2})").find(m.optString("releaseInfo"))?.groupValues?.get(1)?.toIntOrNull() ?: 0
                        if (targetYear == 0 || relYear == 0 || abs(relYear - targetYear) <= 1) {
                            resolvedImdbId = imdb
                            if (name.isNotBlank()) resolvedEnglishTitle = name
                            break
                        }
                    }
                }
            }
        } catch (_: Exception) {
        }

        if (resolvedImdbId.isNotBlank()) break
    }

    return resolvedImdbId to resolvedEnglishTitle
}

private suspend fun searchAllSubtitles(
    rawIdentifier: String,
    archiveItemId: String,
    movieTitle: String,
    movieYear: String,
    directVideoUrl: String = "",
    mediaTypeHint: String? = null,
    tmdbIdHint: Int = 0,
    archiveOnly: Boolean = false
): List<PlayerSubtitleOption> = withContext(Dispatchers.IO) {
    val results = mutableListOf<PlayerSubtitleOption>()
    var archiveEnglishTitle = ""
    var urlExtractedEnglishTitle = ""
    var parsedYear = movieYear.toIntOrNull() ?: 0
    var detectedArchiveConcert = archiveOnly || isConcertTitleOrId(archiveItemId, movieTitle)
    val episodeCtx = parseEpisodeContext(rawIdentifier, movieTitle, directVideoUrl, mediaTypeHint)
    val isCollectionStream = directVideoUrl.contains("archive.org/download/")
    val targetVideoStem = if (isCollectionStream) {
        URLDecoder.decode(directVideoUrl.substringAfterLast("/").substringBeforeLast("."), "UTF-8")
            .lowercase(Locale.ROOT)
    } else {
        ""
    }

    if (isCollectionStream) {
        val rawFileStem = URLDecoder.decode(directVideoUrl.substringAfterLast("/").substringBeforeLast("."), "UTF-8")
        val cleanedStem = cleanMovieTitleForSubtitleSearch(rawFileStem)
        if (cleanedStem.length >= 3 && !cleanedStem.all { it.isDigit() }) {
            urlExtractedEnglishTitle = cleanedStem
        }
    }

    if (archiveItemId.isNotBlank() && !archiveItemId.startsWith("http") && !archiveItemId.startsWith("tmdb-tv-")) {
        try {
            val metaJson = JSONObject(URL("https://archive.org/metadata/$archiveItemId").readText())
            val md = metaJson.optJSONObject("metadata")
            if (md != null) {
                val rawArchTitle = when (val tObj = md.opt("title")) {
                    is JSONArray -> tObj.optString(0)
                    is String -> tObj
                    else -> ""
                }
                val subjectBlob = md.opt("subject")?.toString() ?: ""
                val collectionBlob = md.opt("collection")?.toString() ?: ""
                if (CONCERT_DETECTION_RE.containsMatchIn("$rawArchTitle $subjectBlob $collectionBlob")) {
                    detectedArchiveConcert = true
                }
                val isCollectionMetaTitle = Regex("(?i)\\b(filmography|complete\\s+films|collection|anthology)\\b")
                    .containsMatchIn(rawArchTitle)
                if (rawArchTitle.isNotBlank() && !isCollectionMetaTitle) {
                    if (parsedYear == 0) {
                        parsedYear = Regex("(19\\d{2}|20\\d{2})").find(rawArchTitle)?.groupValues?.get(1)?.toIntOrNull() ?: 0
                    }
                    archiveEnglishTitle = cleanMovieTitleForSubtitleSearch(rawArchTitle)
                }
                if (parsedYear == 0) {
                    val yRaw = md.optString("year").ifBlank { md.optString("date") }
                    parsedYear = Regex("(19\\d{2}|20\\d{2})").find(yRaw)?.groupValues?.get(1)?.toIntOrNull() ?: 0
                }
            }

            val files = metaJson.optJSONArray("files")
            if (files != null) {
                for (i in 0 until files.length()) {
                    val f = files.optJSONObject(i) ?: continue
                    val name = f.optString("name")
                    if (name.endsWith(".srt", ignoreCase = true) || name.endsWith(".vtt", ignoreCase = true)) {
                        val shortName = name.substringAfterLast("/")
                        val srtStem = shortName.substringBeforeLast(".").lowercase(Locale.ROOT)
                        val matchesEpisodeFile = episodeCtx.isSeries &&
                            episodeCtx.season > 0 &&
                            episodeCtx.episode > 0 &&
                            fileMatchesEpisode(shortName, episodeCtx.season, episodeCtx.episode)
                        if (targetVideoStem.isNotEmpty() &&
                            !matchesEpisodeFile &&
                            !srtStem.startsWith(targetVideoStem) &&
                            !targetVideoStem.startsWith(srtStem)
                        ) {
                            continue
                        }
                        val encoded = name.split("/").joinToString("/") { part ->
                            URLEncoder.encode(part, "UTF-8").replace("+", "%20")
                        }
                        results.add(
                            PlayerSubtitleOption(
                                fileName = shortName,
                                language = "Archive",
                                downloadUrl = "https://archive.org/download/$archiveItemId/$encoded",
                                isGzipped = false,
                                fps = extractFpsFromText(shortName),
                                downloads = 500
                            )
                        )
                    }
                }
            }
        } catch (_: Exception) {
        }
    }

    if (detectedArchiveConcert) {
        return@withContext results.distinctBy { it.downloadUrl }
    }

    val (tmdbNumericId, isSeriesForTmdb) = extractTmdbNumericId(rawIdentifier, episodeCtx.isSeries, tmdbIdHint)
    val (tmdbDirectImdbId, tmdbDirectEnTitle, tmdbDirectYear) = resolveImdbAndTitleFromTmdbApi(tmdbNumericId, isSeriesForTmdb)
    if (parsedYear == 0 && tmdbDirectYear > 0) {
        parsedYear = tmdbDirectYear
    }
    val (wikidataImdbId, wikidataEnTitle) = if (tmdbDirectImdbId.startsWith("tt") && tmdbDirectEnTitle.isNotBlank()) {
        tmdbDirectImdbId to tmdbDirectEnTitle
    } else {
        resolveImdbAndTitleFromWikidata(tmdbNumericId, isSeriesForTmdb)
    }

    val cleanLocalizedTitle = cleanMovieTitleForSubtitleSearch(
        if (episodeCtx.isSeries) episodeCtx.seriesTitle else movieTitle
    )
    val translatedEnTitle = if (tmdbDirectEnTitle.isNotBlank()) "" else translateTitleToEnglish(cleanLocalizedTitle)
    val englishQueries = listOf(
        tmdbDirectEnTitle,
        wikidataEnTitle,
        urlExtractedEnglishTitle,
        archiveEnglishTitle,
        translatedEnTitle
    )
        .filter { it.length >= 2 }
        .distinctBy { it.lowercase(Locale.ROOT) }

    val (imdbId, resolvedEnTitle) = when {
        tmdbDirectImdbId.startsWith("tt") ->
            tmdbDirectImdbId to (tmdbDirectEnTitle.ifBlank { wikidataEnTitle }.ifBlank { englishQueries.firstOrNull().orEmpty() })
        wikidataImdbId.startsWith("tt") ->
            wikidataImdbId to (wikidataEnTitle.ifBlank { englishQueries.firstOrNull().orEmpty() })
        else ->
            resolveImdbIdAndEnglishTitle(
                englishQueries = englishQueries,
                localizedQuery = cleanLocalizedTitle,
                targetYear = parsedYear,
                isSeries = episodeCtx.isSeries
            )
    }

    val englishTitleForTextSearch = listOf(
        resolvedEnTitle,
        wikidataEnTitle,
        urlExtractedEnglishTitle,
        archiveEnglishTitle,
        translatedEnTitle,
        cleanLocalizedTitle
    ).firstOrNull { it.length >= 2 } ?: ""

    val allowedLangs = setOf("hrv", "srp", "bos", "eng", "hr", "sr", "bs", "en")

    if (imdbId.startsWith("tt")) {
        try {
            val stremEndpoint = if (episodeCtx.isSeries && episodeCtx.season > 0 && episodeCtx.episode > 0) {
                "https://opensubtitles-v3.strem.io/subtitles/series/$imdbId:${episodeCtx.season}:${episodeCtx.episode}.json"
            } else {
                "https://opensubtitles-v3.strem.io/subtitles/movie/$imdbId.json"
            }
            val conn = URL(stremEndpoint).openConnection() as HttpURLConnection
            conn.setRequestProperty("User-Agent", "Mozilla/5.0")
            conn.connectTimeout = 6500
            conn.readTimeout = 7500
            if (conn.responseCode == 200) {
                val subsArr = JSONObject(conn.inputStream.bufferedReader().use { it.readText() })
                    .optJSONArray("subtitles")
                if (subsArr != null) {
                    var idxCounter = 0
                    for (i in 0 until subsArr.length()) {
                        val obj = subsArr.optJSONObject(i) ?: continue
                        val rawLang = obj.optString("lang").trim().lowercase()
                        if (rawLang !in allowedLangs) continue
                        val dlUrl = obj.optString("url").trim()
                        if (!dlUrl.startsWith("http")) continue

                        idxCounter++
                        val normLang = when (rawLang) {
                            "hr", "hrv" -> "HRV"
                            "sr", "srp" -> "SRP"
                            "bs", "bos" -> "BOS"
                            else -> "ENG"
                        }
                        val urlTail = URLDecoder.decode(dlUrl.substringAfterLast("/").substringBefore("?"), "UTF-8")
                        val seSuffix = if (episodeCtx.isSeries && episodeCtx.season > 0 && episodeCtx.episode > 0) {
                            String.format(Locale.US, " S%02dE%02d", episodeCtx.season, episodeCtx.episode)
                        } else {
                            ""
                        }
                        val displayTitle = (englishTitleForTextSearch.ifBlank { movieTitle }) + seSuffix
                        val fileName = if (urlTail.endsWith(".srt", ignoreCase = true) && urlTail.length > 6) {
                            urlTail
                        } else {
                            "$displayTitle ($normLang #$idxCounter).srt"
                        }
                        if (episodeCtx.isSeries && episodeCtx.season > 0 && episodeCtx.episode > 0) {
                            val hasAnyEpMarker = Regex("(?i)(?:\\bS\\d{1,2}\\s*[-_.]?\\s*E\\d{1,3}\\b|\\b\\d{1,2}x\\d{1,3}\\b)").containsMatchIn(fileName)
                            if (hasAnyEpMarker && !fileMatchesEpisode(fileName, episodeCtx.season, episodeCtx.episode)) {
                                continue
                            }
                        }
                        val detectedFps = extractFpsFromText("$fileName $dlUrl")
                        results.add(
                            PlayerSubtitleOption(
                                fileName = fileName,
                                language = normLang,
                                downloadUrl = dlUrl,
                                isGzipped = dlUrl.endsWith(".gz", ignoreCase = true),
                                fps = detectedFps,
                                downloads = 300 - idxCounter.coerceAtMost(250)
                            )
                        )
                    }
                }
            }
        } catch (_: Exception) {
        }
    }

    val numericImdb = imdbId.removePrefix("tt").trimStart('0')
    val langs = listOf("hrv", "srp", "bos", "eng")
    if (numericImdb.isNotBlank() && numericImdb.all { it.isDigit() }) {
        val parallelOsHits = coroutineScope {
            langs.map { lang ->
                async {
                    val langHits = mutableListOf<PlayerSubtitleOption>()
                    try {
                        val apiUrl = if (episodeCtx.isSeries && episodeCtx.season > 0 && episodeCtx.episode > 0) {
                            "https://rest.opensubtitles.org/search/episode-${episodeCtx.episode}/imdbid-$numericImdb/season-${episodeCtx.season}/sublanguageid-$lang"
                        } else {
                            "https://rest.opensubtitles.org/search/imdbid-$numericImdb/sublanguageid-$lang"
                        }
                        val conn = URL(apiUrl).openConnection() as HttpURLConnection
                        conn.setRequestProperty("User-Agent", "VLSub 0.10.2")
                        conn.setRequestProperty("X-User-Agent", "VLSub 0.10.2")
                        conn.connectTimeout = 3000
                        conn.readTimeout = 3500
                        if (conn.responseCode == 200) {
                            val arr = JSONArray(conn.inputStream.bufferedReader().use { it.readText() })
                            for (i in 0 until arr.length().coerceAtMost(8)) {
                                val obj = arr.optJSONObject(i) ?: continue
                                val subFile = obj.optString("SubFileName")
                                val dlLink = obj.optString("SubDownloadLink")
                                val apiFps = obj.optString("MovieFPS").toFloatOrNull()?.takeIf { it in 15f..120f } ?: 0f
                                val resolvedFps = if (apiFps > 0f) apiFps else extractFpsFromText(subFile)
                                val dlCount = obj.optString("SubDownloadsCnt").toIntOrNull() ?: 0
                                if (subFile.isNotBlank() && dlLink.isNotBlank()) {
                                    if (episodeCtx.isSeries && episodeCtx.season > 0 && episodeCtx.episode > 0) {
                                        val subObjSeason = obj.optString("SeriesSeason").toIntOrNull() ?: 0
                                        val subObjEp = obj.optString("SeriesEpisode").toIntOrNull() ?: 0
                                        val metaMatches = (subObjSeason == episodeCtx.season && subObjEp == episodeCtx.episode)
                                        val hasMarker = Regex("(?i)(?:\\bS\\d{1,2}\\s*[-_.]?\\s*E\\d{1,3}\\b|\\b\\d{1,2}x\\d{1,3}\\b)").containsMatchIn(subFile)
                                        if ((subObjSeason > 0 && subObjEp > 0 && !metaMatches) || (hasMarker && !fileMatchesEpisode(subFile, episodeCtx.season, episodeCtx.episode))) {
                                            continue
                                        }
                                    }
                                    langHits.add(
                                        PlayerSubtitleOption(
                                            fileName = subFile,
                                            language = lang.uppercase(),
                                            downloadUrl = dlLink,
                                            isGzipped = dlLink.endsWith(".gz", ignoreCase = true),
                                            fps = resolvedFps,
                                            downloads = dlCount
                                        )
                                    )
                                }
                            }
                        }
                    } catch (_: Exception) {
                    }
                    langHits
                }
            }.awaitAll().flatten()
        }
        results.addAll(parallelOsHits)
    }

    if (results.none { it.language in setOf("HRV", "SRP", "BOS") }) {
        try {
            val osQueries = listOf(englishTitleForTextSearch, cleanLocalizedTitle)
                .filter { it.length >= 2 }
                .distinctBy { it.lowercase(Locale.ROOT) }
            for (qItem in osQueries) {
                val queryWithEp = if (episodeCtx.isSeries && episodeCtx.season > 0 && episodeCtx.episode > 0) {
                    String.format(Locale.US, "%s S%02dE%02d", qItem, episodeCtx.season, episodeCtx.episode)
                } else {
                    qItem
                }
                val v1Hits = com.example.mediastudio.data.api.OpenSubtitlesModule.searchAvailableSubtitles(
                    rawTitle = queryWithEp,
                    movieYear = if (episodeCtx.isSeries) "" else parsedYear.takeIf { it > 0 }?.toString().orEmpty()
                )
                for (hit in v1Hits) {
                    val langCode = Regex("^\\[([A-Z]{2,3})\\]").find(hit.title)?.groupValues?.get(1) ?: "HRV"
                    results.add(
                        PlayerSubtitleOption(
                            fileName = hit.title,
                            language = langCode,
                            downloadUrl = "osv1://${hit.fileId}",
                            isGzipped = false,
                            fps = hit.fps,
                            downloads = 450
                        )
                    )
                }
                if (v1Hits.isNotEmpty()) break
            }
        } catch (_: Exception) {
        }
    }

    if (results.none { it.language in setOf("HRV", "SRP", "BOS", "ENG") } && englishTitleForTextSearch.length >= 2) {
        val strictWords = normalizeTitleWordsForMatch(englishTitleForTextSearch)
        val cleanBaseTitle = englishTitleForTextSearch
            .replace(Regex("[^\\p{L}\\p{N}\\s]"), " ")
            .replace(Regex("\\s+"), " ")
            .trim()
            .lowercase(Locale.ROOT)

        if (cleanBaseTitle.length >= 2 && strictWords.isNotEmpty()) {
            val encodedBase = URLEncoder.encode(cleanBaseTitle, "UTF-8").replace("+", "%20")
            val seSuffix = if (episodeCtx.isSeries && episodeCtx.season > 0 && episodeCtx.episode > 0) {
                String.format(Locale.US, " s%02de%02d", episodeCtx.season, episodeCtx.episode)
            } else {
                ""
            }
            val encodedWithSe = URLEncoder.encode(cleanBaseTitle + seSuffix, "UTF-8").replace("+", "%20")

            for (lang in langs) {
                val candidateEndpoints = if (episodeCtx.isSeries && episodeCtx.season > 0 && episodeCtx.episode > 0) {
                    listOf(
                        "https://rest.opensubtitles.org/search/episode-${episodeCtx.episode}/query-$encodedBase/season-${episodeCtx.season}/sublanguageid-$lang",
                        "https://rest.opensubtitles.org/search/query-$encodedWithSe/sublanguageid-$lang"
                    )
                } else {
                    listOf("https://rest.opensubtitles.org/search/query-$encodedBase/sublanguageid-$lang")
                }

                for (apiUrl in candidateEndpoints) {
                    try {
                        val conn = URL(apiUrl).openConnection() as HttpURLConnection
                        conn.setRequestProperty("User-Agent", "VLSub 0.10.2")
                        conn.setRequestProperty("X-User-Agent", "VLSub 0.10.2")
                        conn.connectTimeout = 5000
                        conn.readTimeout = 5000
                        if (conn.responseCode == 200) {
                            val arr = JSONArray(conn.inputStream.bufferedReader().use { it.readText() })
                            for (i in 0 until arr.length().coerceAtMost(6)) {
                                val obj = arr.optJSONObject(i) ?: continue
                                val subFile = obj.optString("SubFileName")
                                val dlLink = obj.optString("SubDownloadLink")
                                if (subFile.isBlank() || dlLink.isBlank()) continue
                                if (episodeCtx.isSeries && episodeCtx.season > 0 && episodeCtx.episode > 0) {
                                    val subObjSeason = obj.optString("SeriesSeason").toIntOrNull() ?: 0
                                    val subObjEp = obj.optString("SeriesEpisode").toIntOrNull() ?: 0
                                    val metaMatches = (subObjSeason == episodeCtx.season && subObjEp == episodeCtx.episode)
                                    if (!metaMatches && !fileMatchesEpisode(subFile, episodeCtx.season, episodeCtx.episode)) {
                                        continue
                                    }
                                }
                                if (!titlesMatchStrictly(strictWords, cleanMovieTitleForSubtitleSearch(subFile))) continue

                                val apiFps = obj.optString("MovieFPS").toFloatOrNull()?.takeIf { it in 15f..120f } ?: 0f
                                val resolvedFps = if (apiFps > 0f) apiFps else extractFpsFromText(subFile)
                                val dlCount = obj.optString("SubDownloadsCnt").toIntOrNull() ?: 0
                                results.add(
                                    PlayerSubtitleOption(
                                        fileName = subFile,
                                        language = lang.uppercase(),
                                        downloadUrl = dlLink,
                                        isGzipped = dlLink.endsWith(".gz", ignoreCase = true),
                                        fps = resolvedFps,
                                        downloads = dlCount
                                    )
                                )
                            }
                        }
                    } catch (_: Exception) {
                    }
                }
            }
        }
    }

    results.distinctBy { it.downloadUrl }
}

private suspend fun downloadSubtitleText(sub: PlayerSubtitleOption): String = withContext(Dispatchers.IO) {
    try {
        if (sub.downloadUrl.startsWith("osv1://")) {
            val fid = sub.downloadUrl.removePrefix("osv1://").toIntOrNull() ?: return@withContext ""
            val dlRes = com.example.mediastudio.data.api.OpenSubtitlesModule.api.getDownloadLink(
                com.example.mediastudio.data.api.DownloadRequest(fid)
            )
            val realLink = dlRes.link ?: return@withContext ""
            val bytes = URL(realLink).readBytes()
            var txt = String(bytes, Charsets.UTF_8)
            if (txt.contains('�')) txt = String(bytes, Charset.forName("Windows-1250"))
            return@withContext txt
        }
        val conn = URL(sub.downloadUrl).openConnection() as HttpURLConnection
        conn.instanceFollowRedirects = true
        conn.setRequestProperty("User-Agent", "Mozilla/5.0")
        conn.connectTimeout = 8000
        conn.readTimeout = 8000
        val bytes = conn.inputStream.use { it.readBytes() }

        val hasGzipHeader = bytes.size >= 2 && bytes[0] == 0x1f.toByte() && bytes[1] == 0x8b.toByte()
        val rawText = if (sub.isGzipped || hasGzipHeader) {
            GZIPInputStream(ByteArrayInputStream(bytes)).readBytes()
        } else {
            bytes
        }

        var text = String(rawText, Charsets.UTF_8)
        if (text.contains('\uFFFD')) {
            text = String(rawText, Charset.forName("windows-1250"))
        }
        text
    } catch (e: Exception) {
        e.printStackTrace()
        ""
    }
}

private fun parseSrtContent(rawSrt: String, fallbackFps: Float = 23.976f): List<SrtCue> {
    if (rawSrt.isBlank()) return emptyList()
    val normalized = rawSrt.replace("\uFEFF", "").replace("\r\n", "\n").replace("\r", "\n")
    val blocks = normalized.split(Regex("\n\\s*\n"))
    val cues = mutableListOf<SrtCue>()
    val fullTimeRegex = Regex("(\\d{1,2}):(\\d{2}):(\\d{2})[,.](\\d{3})\\s*-->\\s*(\\d{1,2}):(\\d{2}):(\\d{2})[,.](\\d{3})")
    val shortVttRegex = Regex("(\\d{1,2}):(\\d{2})[,.](\\d{3})\\s*-->\\s*(\\d{1,2}):(\\d{2})[,.](\\d{3})")

    for (block in blocks) {
        val lines = block.trim().lines()
        if (lines.size < 2) continue
        val timeLineIndex = lines.indexOfFirst { it.contains("-->") }
        if (timeLineIndex == -1) continue

        val timeLine = lines[timeLineIndex]
        val fullMatch = fullTimeRegex.find(timeLine)
        val shortMatch = if (fullMatch == null) shortVttRegex.find(timeLine) else null

        val (startMs, endMs) = when {
            fullMatch != null -> {
                toMillis(
                    fullMatch.groupValues[1].toLong(),
                    fullMatch.groupValues[2].toLong(),
                    fullMatch.groupValues[3].toLong(),
                    fullMatch.groupValues[4].toLong()
                ) to toMillis(
                    fullMatch.groupValues[5].toLong(),
                    fullMatch.groupValues[6].toLong(),
                    fullMatch.groupValues[7].toLong(),
                    fullMatch.groupValues[8].toLong()
                )
            }
            shortMatch != null -> {
                toMillis(
                    0L,
                    shortMatch.groupValues[1].toLong(),
                    shortMatch.groupValues[2].toLong(),
                    shortMatch.groupValues[3].toLong()
                ) to toMillis(
                    0L,
                    shortMatch.groupValues[4].toLong(),
                    shortMatch.groupValues[5].toLong(),
                    shortMatch.groupValues[6].toLong()
                )
            }
            else -> continue
        }

        val text = lines.drop(timeLineIndex + 1)
            .joinToString("\n")
            .replace(Regex("<[^>]*>"), "")
            .trim()

        if (text.isNotEmpty()) {
            cues.add(SrtCue(startMs, endMs, text))
        }
    }
    if (cues.isEmpty()) {
        val microDvdRegex = Regex("^\\{(\\d+)\\}\\{(\\d+)\\}(.+)$")
        var effectiveFps = if (fallbackFps in 15f..60f) fallbackFps else 23.976f
        for (rawLine in normalized.lines()) {
            val line = rawLine.trim()
            val m = microDvdRegex.matchEntire(line) ?: continue
            val startFrame = m.groupValues[1].toLongOrNull() ?: continue
            val endFrame = m.groupValues[2].toLongOrNull() ?: continue
            val bodyRaw = m.groupValues[3].trim()
            if (startFrame <= 1L && endFrame <= 1L && bodyRaw.toFloatOrNull() != null) {
                val hdrFps = bodyRaw.toFloat()
                if (hdrFps in 15f..60f) effectiveFps = hdrFps
                continue
            }
            val startMs = ((startFrame * 1000.0) / effectiveFps).toLong()
            val endMs = ((endFrame * 1000.0) / effectiveFps).toLong().coerceAtLeast(startMs + 500L)
            val cleanText = bodyRaw
                .replace("|", "\n")
                .replace(Regex("\\{[^}]*\\}"), "")
                .replace(Regex("<[^>]*>"), "")
                .trim()
            if (cleanText.isNotEmpty()) {
                cues.add(SrtCue(startMs, endMs, cleanText))
            }
        }
    }
    return cues
}

private fun toMillis(h: Long, m: Long, s: Long, ms: Long): Long {
    return h * 3600000L + m * 60000L + s * 1000L + ms
}

private fun formatTime(ms: Long): String {
    if (ms <= 0L) return "00:00"
    val totalSeconds = ms / 1000
    val minutes = (totalSeconds / 60) % 60
    val hours = totalSeconds / 3600
    val seconds = totalSeconds % 60
    return if (hours > 0) String.format("%d:%02d:%02d", hours, minutes, seconds)
    else String.format("%02d:%02d", minutes, seconds)
}
