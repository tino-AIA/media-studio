package com.example.mediastudio.ui.screens

import android.graphics.Bitmap
import android.os.SystemClock
import android.widget.Toast
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.focusable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.outlined.FavoriteBorder
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.composed
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.rememberAsyncImagePainter
import coil.request.ImageRequest
import coil.size.Scale
import com.example.mediastudio.data.api.ArchiveMetadataModule
import com.example.mediastudio.data.api.PosterFetcher
import com.example.mediastudio.data.api.StreamPrewarmManager
import com.example.mediastudio.data.api.SeriesEpisode
import com.example.mediastudio.data.api.SeriesSeason
import com.example.mediastudio.data.api.SupabaseRepository
import com.example.mediastudio.data.model.ArchiveMovie
import com.example.mediastudio.ui.viewmodel.HomeViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

private const val SERIES_TMDB_API_KEY = "8265bd1679663a7ea12ac168da84d2e8"

private data class TmdbSeriesDetailsHr(
    val hrName: String = "",
    val origName: String = "",
    val overviewHr: String = "",
    val cast: String = "",
    val creators: String = "",
    val backdropUrl: String = ""
)

private fun Modifier.throttleSeriesVerticalDpad(minIntervalMs: Long = 105L): Modifier = composed {
    var lastVerticalStepTime by remember { mutableLongStateOf(0L) }
    this.onPreviewKeyEvent { event ->
        if (event.type == KeyEventType.KeyDown &&
            (event.key == Key.DirectionUp || event.key == Key.DirectionDown)
        ) {
            val now = SystemClock.uptimeMillis()
            if (now - lastVerticalStepTime < minIntervalMs) {
                true
            } else {
                lastVerticalStepTime = now
                false
            }
        } else {
            false
        }
    }
}

private fun seriesNeedsCroatianTranslation(text: String): Boolean {
    val trimmed = text.trim()
    if (trimmed.length < 12) return false
    val padded = " ${trimmed.lowercase()} "

    val foreignMarkers = listOf(
        " the ", " and ", " with ", " from ", " into ", " their ", " his ", " her ",
        " which ", " while ", " after ", " before ", " through ", " against ", " about ",
        " when ", " where ", " who ", " whom ", " whose ", " story ", " series ", " show ",
        " der ", " die ", " das ", " und ", " mit ", " von ", " ein ", " eine ", " ist ", " auf ",
        " le ", " la ", " les ", " des ", " une ", " dans ", " pour ", " avec ", " sur ", " est ",
        " el ", " los ", " las ", " del ", " una ", " por ", " para ", " con ", " que ", " como ",
        " che ", " gli ", " della ", " delle ", " nel ", " nella ", " sono ", " stato "
    )
    val foreignHits = foreignMarkers.count { padded.contains(it) }

    val croatianMarkers = listOf(
        " je ", " su ", " bio ", " bila ", " bilo ", " koji ", " koja ", " koje ", " kojeg ",
        " nakon ", " tijekom ", " između ", " prema ", " dok ", " ali ", " jer ", " kada ",
        " njegov ", " njezin ", " njihov ", " kako ", " zbog ", " kroz ", " protiv ", " svijet ",
        " život ", " priča ", " obitelj ", " prijatelj ", " grad ", " godina ", " godine "
    )
    val hrHits = croatianMarkers.count { padded.contains(it) }
    val hasHrDiacritics = trimmed.any { it in "čćžšđČĆŽŠĐ" }

    if (foreignHits >= 1 && hrHits == 0 && !hasHrDiacritics) return true
    if (foreignHits >= 2 && foreignHits > hrHits) return true
    if (hrHits == 0 && !hasHrDiacritics && trimmed.length >= 16) return true
    return false
}

private suspend fun translateSeriesDescriptionToCroatian(text: String): String = withContext(Dispatchers.IO) {
    val trimmedInput = text.trim()
    if (trimmedInput.isBlank() || trimmedInput.startsWith("Opis za ovaj naslov") || !seriesNeedsCroatianTranslation(trimmedInput)) {
        return@withContext trimmedInput
    }
    try {
        val limitedText = trimmedInput
            .replace("\r\n", "\n")
            .replace(Regex("\\n+"), ". ")
            .take(1600)
        val sentences = limitedText.split(Regex("(?<=[.!?])\\s+"))
        val translatedBuilder = StringBuilder()

        for (sentence in sentences) {
            val trimmed = sentence.trim()
            if (trimmed.isEmpty()) continue
            val encoded = URLEncoder.encode(trimmed, "UTF-8")
            val urlStr = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=hr&dt=t&q=$encoded"
            val conn = URL(urlStr).openConnection() as HttpURLConnection
            conn.setRequestProperty("User-Agent", "Mozilla/5.0")
            conn.connectTimeout = 5000
            conn.readTimeout = 5000

            val response = conn.inputStream.bufferedReader().use { it.readText() }
            val jsonArray = JSONArray(response)
            val parts = jsonArray.getJSONArray(0)
            for (i in 0 until parts.length()) {
                translatedBuilder.append(parts.getJSONArray(i).getString(0))
            }
            translatedBuilder.append(" ")
        }
        translatedBuilder.toString().trim().ifBlank { trimmedInput }
    } catch (_: Exception) {
        trimmedInput
    }
}

private fun formatSeriesGenresHr(genres: List<String>): String {
    return genres
        .map { it.trim() }
        .filter { it.isNotBlank() && !it.startsWith("18+") }
        .distinct()
        .joinToString(", ")
}

private fun extractSeriesAwardsHr(text: String): String {
    if (text.isBlank()) return ""
    val keys = listOf(
        "emmy", "oscar", "zlatni globus", "golden globe", "bafta",
        "nagrada", "nagradu", "nagrađen", "nagrađena", "award"
    )
    return text.split(Regex("(?<=[.!?])\\s+"))
        .filter { s -> keys.any { k -> s.lowercase().contains(k) } }
        .map { it.trim() }
        .distinct()
        .take(2)
        .joinToString(" ")
}

private fun extractSeriesCastHr(text: String): String {
    val m = Regex("(?i)(?:glavne uloge|glavni glumci|uloge|glume|starring|cast)\\s*[:\\-–]?\\s*([^\\n.]{4,160})").find(text)
    return m?.groupValues?.get(1)?.trim().orEmpty()
}

private suspend fun fetchTmdbSeriesDetailsHr(tmdbId: Int, title: String): TmdbSeriesDetailsHr = withContext(Dispatchers.IO) {
    try {
        var resolvedId = tmdbId
        if (resolvedId <= 0) {
            val cleanTitle = title.replace(Regex("\\(\\d{4}\\)"), "").trim()
            if (cleanTitle.length >= 2) {
                val encodedQ = URLEncoder.encode(cleanTitle, "UTF-8")
                val searchUrl = "https://api.themoviedb.org/3/search/tv?api_key=$SERIES_TMDB_API_KEY&query=$encodedQ&language=hr-HR"
                val conn = URL(searchUrl).openConnection() as HttpURLConnection
                conn.connectTimeout = 2500
                conn.readTimeout = 2500
                val obj = JSONObject(conn.inputStream.bufferedReader().use { it.readText() })
                resolvedId = obj.optJSONArray("results")?.optJSONObject(0)?.optInt("id", 0) ?: 0
            }
        }
        if (resolvedId <= 0) return@withContext TmdbSeriesDetailsHr()

        val hrUrl = "https://api.themoviedb.org/3/tv/$resolvedId?api_key=$SERIES_TMDB_API_KEY&language=hr-HR&append_to_response=credits"
        val hrConn = URL(hrUrl).openConnection() as HttpURLConnection
        hrConn.connectTimeout = 2500
        hrConn.readTimeout = 2500
        val hrObj = JSONObject(hrConn.inputStream.bufferedReader().use { it.readText() })

        val hrName = hrObj.optString("name", "").trim()
        val origName = hrObj.optString("original_name", "").trim()
        var overviewHr = hrObj.optString("overview", "").trim()
        val backdropPath = hrObj.optString("backdrop_path", "").trim()
        val resolvedBackdrop = if (backdropPath.startsWith("/")) {
            "https://image.tmdb.org/t/p/w1280$backdropPath"
        } else {
            ""
        }

        if (overviewHr.isBlank()) {
            val enUrl = "https://api.themoviedb.org/3/tv/$resolvedId?api_key=$SERIES_TMDB_API_KEY&language=en-US"
            val enConn = URL(enUrl).openConnection() as HttpURLConnection
            enConn.connectTimeout = 2500
            enConn.readTimeout = 2500
            val enObj = JSONObject(enConn.inputStream.bufferedReader().use { it.readText() })
            val enOverview = enObj.optString("overview", "").trim()
            if (enOverview.isNotBlank()) {
                overviewHr = translateSeriesDescriptionToCroatian(enOverview)
            }
        } else {
            overviewHr = translateSeriesDescriptionToCroatian(overviewHr)
        }

        val creatorsArr = hrObj.optJSONArray("created_by")
        val creatorNames = mutableListOf<String>()
        if (creatorsArr != null) {
            for (i in 0 until creatorsArr.length()) {
                val cName = creatorsArr.optJSONObject(i)?.optString("name", "")?.trim().orEmpty()
                if (cName.isNotBlank() && cName !in creatorNames) creatorNames.add(cName)
            }
        }

        val castArr = hrObj.optJSONObject("credits")?.optJSONArray("cast")
        val castNames = mutableListOf<String>()
        if (castArr != null) {
            for (i in 0 until minOf(castArr.length(), 6)) {
                val n = castArr.optJSONObject(i)?.optString("name", "")?.trim().orEmpty()
                if (n.isNotBlank() && n !in castNames) castNames.add(n)
            }
        }

        TmdbSeriesDetailsHr(
            hrName = hrName,
            origName = origName,
            overviewHr = overviewHr,
            cast = castNames.joinToString(", "),
            creators = creatorNames.joinToString(", "),
            backdropUrl = resolvedBackdrop
        )
    } catch (_: Exception) {
        TmdbSeriesDetailsHr()
    }
}

private suspend fun fetchSeriesWikiHr(titlesToTry: List<String>): String = withContext(Dispatchers.IO) {
    val cleanTitles = titlesToTry
        .map { it.replace(Regex("\\(\\d{4}\\)"), "").trim() }
        .filter { it.isNotBlank() }
        .distinct()

    for (clean in cleanTitles) {
        for (q in listOf("$clean (TV serija)", "$clean (serija)", clean)) {
            try {
                val encoded = URLEncoder.encode(q, "UTF-8")
                val url = URL("https://hr.wikipedia.org/w/api.php?action=query&titles=$encoded&prop=extracts&exintro=1&explaintext=1&format=json&redirects=1")
                val conn = url.openConnection() as HttpURLConnection
                conn.setRequestProperty("User-Agent", "Mozilla/5.0")
                conn.connectTimeout = 2500
                conn.readTimeout = 2500
                val json = JSONObject(conn.inputStream.bufferedReader().use { it.readText() })
                val pages = json.getJSONObject("query").getJSONObject("pages")
                val pageId = pages.keys().next()
                if (pageId != "-1") {
                    val extract = pages.getJSONObject(pageId).optString("extract").trim()
                    if (extract.length > 35) return@withContext extract.take(1200)
                }
            } catch (_: Exception) {
            }
        }
    }
    ""
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalComposeUiApi::class)
@Composable
fun SeriesScreen(
    series: ArchiveMovie,
    viewModel: HomeViewModel,
    onEpisodeClick: (SeriesEpisode, List<SeriesEpisode>, Int) -> Unit,
    onBackClick: () -> Unit
) {
    val context = LocalContext.current
    var seasons by remember { mutableStateOf<List<SeriesSeason>>(emptyList()) }
    var selectedSeasonIndex by remember { mutableIntStateOf(0) }
    var seriesDescription by remember { mutableStateOf("") }
    var seriesGenreHr by remember { mutableStateOf("") }
    var seriesDirectorHr by remember { mutableStateOf("") }
    var seriesCastHr by remember { mutableStateOf("") }
    var seriesAwardsHr by remember { mutableStateOf("") }
    var seriesCountryHr by remember { mutableStateOf("") }
    var showFullInfoOverlay by remember { mutableStateOf(false) }
    var isLoading by remember { mutableStateOf(true) }

    val backButtonFocusRequester = remember { FocusRequester() }
    val infoCardFocusRequester = remember { FocusRequester() }
    val favButtonFocusRequester = remember { FocusRequester() }

    val firstArchiveId = series.identifier.split(",").first()
    val sbItem = remember(series.identifier) {
        SupabaseRepository.getCatalogItem(series.identifier)
    }
    var posterUrl by remember(series.identifier) {
        mutableStateOf(sbItem?.posterUrl.orEmpty().ifBlank { "https://archive.org/services/img/$firstArchiveId" })
    }
    var backdropUrl by remember(series.identifier) {
        mutableStateOf(sbItem?.backdropUrl.orEmpty())
    }

    val resolvedYear = remember(series.identifier, series.year, series.title) {
        series.year?.takeIf { it.isNotBlank() && it != "0" }
            ?: sbItem?.releaseYear?.takeIf { it > 0 }?.toString()
            ?: Regex("\\(\\s*(19\\d{2}|20\\d{2})\\s*\\)").find(series.title)?.groupValues?.get(1)
            ?: ""
    }

    val headerTitleWithYear = remember(series.title, resolvedYear) {
        if (resolvedYear.isNotBlank() && !series.title.contains(resolvedYear)) {
            "${series.title} ($resolvedYear)"
        } else {
            series.title
        }
    }

    val favInteractionSource = remember { MutableInteractionSource() }
    val isFavFocused by favInteractionSource.collectIsFocusedAsState()

    val infoInteractionSource = remember { MutableInteractionSource() }
    val isInfoFocused by infoInteractionSource.collectIsFocusedAsState()
    val infoScrollState = rememberScrollState()
    val coroutineScope = rememberCoroutineScope()

    val isFavorite = viewModel.favoriteMovies.collectAsState().value.any { it.identifier == series.identifier }

    BackHandler {
        if (showFullInfoOverlay) {
            showFullInfoOverlay = false
        } else {
            onBackClick()
        }
    }

    LaunchedEffect(series.identifier) {
        isLoading = true
        val item = SupabaseRepository.getCatalogItem(series.identifier)
        posterUrl = item?.posterUrl.orEmpty().ifBlank {
            PosterFetcher.fetchPoster(series.title, isSeries = true, series.identifier)
                .ifBlank { "https://archive.org/services/img/$firstArchiveId" }
        }
        if (!item?.backdropUrl.isNullOrBlank()) {
            backdropUrl = item!!.backdropUrl
        }
        seriesGenreHr = formatSeriesGenresHr(item?.genres.orEmpty())
        seriesCountryHr = item?.productionCountries?.joinToString(", ").orEmpty()
        val (dbDesc, fullInfo, tmdbSeries) = coroutineScope {
            val descDef = async {
                item?.descriptionHr?.takeIf { it.isNotBlank() } ?: SupabaseRepository.loadItemDescription(series.identifier)
            }
            val infoDef = async {
                SupabaseRepository.loadSeriesEpisodes(series.identifier)
                ArchiveMetadataModule.fetchSeriesFullInfo(series.identifier, series.title)
            }
            val tmdbDef = async { fetchTmdbSeriesDetailsHr(item?.tmdbId ?: 0, series.title) }
            Triple(descDef.await(), infoDef.await(), tmdbDef.await())
        }
        if (backdropUrl.isBlank() && tmdbSeries.backdropUrl.isNotBlank()) {
            backdropUrl = tmdbSeries.backdropUrl
        }
        val archiveDesc = fullInfo.description.takeIf {
            it.isNotBlank() && !it.startsWith("Opis za ovaj naslov")
        }.orEmpty()

        // Wikipediju zovemo samo ako ni TMDB ni baza nemaju kratki sadržaj
        val wikiHr = if (tmdbSeries.overviewHr.isBlank() && dbDesc.isBlank()) {
            fetchSeriesWikiHr(listOf(tmdbSeries.hrName, series.title, tmdbSeries.origName))
        } else {
            ""
        }
        val dbDescHr = translateSeriesDescriptionToCroatian(dbDesc)
        val archiveDescHr = translateSeriesDescriptionToCroatian(archiveDesc)

        val tmdbOverviewClean = translateSeriesDescriptionToCroatian(tmdbSeries.overviewHr)
        var finalHrDesc = tmdbOverviewClean
            .ifBlank { wikiHr }
            .ifBlank { dbDescHr }
            .ifBlank { archiveDescHr }
        if (finalHrDesc.isNotBlank() && seriesNeedsCroatianTranslation(finalHrDesc)) {
            finalHrDesc = translateSeriesDescriptionToCroatian(finalHrDesc)
        }

        seriesDescription = finalHrDesc

        val combinedText = listOf(finalHrDesc, wikiHr, dbDescHr, archiveDescHr)
            .filter { it.isNotBlank() }
            .joinToString("\n")
        seriesDirectorHr = tmdbSeries.creators
        seriesCastHr = tmdbSeries.cast.ifBlank { extractSeriesCastHr(combinedText) }
        seriesAwardsHr = extractSeriesAwardsHr(combinedText)

        if (fullInfo.seasons.isEmpty()) {
            viewModel.removeSeriesFromUi(series.identifier)
            Toast.makeText(
                context,
                "Serija se trenutno ažurira (nepotpuna 1. sezona) — uklonjeno iz prikaza.",
                Toast.LENGTH_SHORT
            ).show()
            isLoading = false
            onBackClick()
            return@LaunchedEffect
        }
        seasons = fullInfo.seasons
        selectedSeasonIndex = 0
        isLoading = false
    }

    val activeSeason = seasons.getOrNull(selectedSeasonIndex)
    val visibleEpisodes = activeSeason?.episodes ?: emptyList()

    LaunchedEffect(visibleEpisodes) {
        val firstUrl = visibleEpisodes.firstOrNull()?.fileUrl.orEmpty()
        if (firstUrl.startsWith("http")) {
            StreamPrewarmManager.prewarmStreamHeader(context, firstUrl)
        }
    }

    Scaffold(
        topBar = {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(40.dp)
                    .background(Color.Black)
                    .padding(horizontal = 16.dp)
                    .onPreviewKeyEvent { event ->
                        event.type == KeyEventType.KeyDown && event.key == Key.DirectionUp
                    },
                verticalAlignment = Alignment.CenterVertically
            ) {
                TvHighlightIconButton(
                    onClick = {
                        if (showFullInfoOverlay) {
                            showFullInfoOverlay = false
                        } else {
                            onBackClick()
                        }
                    },
                    contentDescription = "Povratak",
                    modifier = Modifier.focusRequester(backButtonFocusRequester)
                ) {
                    Icon(
                        Icons.Default.ArrowBack,
                        contentDescription = "Povratak",
                        tint = Color.White,
                        modifier = Modifier.size(16.dp)
                    )
                }
                Spacer(modifier = Modifier.width(8.dp))
                Text(
                    text = series.title,
                    color = Color.White,
                    fontWeight = FontWeight.Bold,
                    fontSize = 14.5.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
                if (!isLoading) {
                    val yearPrefix = if (resolvedYear.isNotBlank()) "  •  $resolvedYear" else ""
                    val totalEps = seasons.sumOf { it.episodes.size }
                    val seasonInfo = if (seasons.size > 1) "  •  ${seasons.size} sez." else ""
                    Text(
                        text = "$yearPrefix$seasonInfo  •  $totalEps ep.",
                        color = Color.Gray,
                        fontSize = 12.sp,
                        maxLines = 1
                    )
                }
            }
        },
        containerColor = Color.Black
    ) { paddingValues ->
        if (isLoading) {
            Box(
                modifier = Modifier.fillMaxSize().padding(paddingValues),
                contentAlignment = Alignment.Center
            ) {
                CircularProgressIndicator(color = Color.Red)
            }
        } else if (showFullInfoOverlay) {
            val closeInfoFocus = remember { FocusRequester() }
            LaunchedEffect(Unit) {
                try { closeInfoFocus.requestFocus() } catch (_: Exception) {}
            }
            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .background(Color(0xFF10131A))
                    .padding(paddingValues)
                    .padding(horizontal = 36.dp, vertical = 20.dp)
            ) {
                Row(
                    modifier = Modifier.fillMaxSize(),
                    horizontalArrangement = Arrangement.spacedBy(42.dp)
                ) {
                    Column(
                        modifier = Modifier
                            .weight(1.1f)
                            .verticalScroll(rememberScrollState()),
                        verticalArrangement = Arrangement.spacedBy(12.dp)
                    ) {
                        Text(
                            text = "Kratki sadržaj",
                            color = Color(0xFF9CA3AF),
                            fontSize = 13.sp,
                            fontWeight = FontWeight.SemiBold
                        )
                        Text(
                            text = seriesDescription.ifBlank { "Opis trenutno nije dostupan." },
                            color = Color(0xFFE5E7EB),
                            fontSize = 15.sp,
                            lineHeight = 23.sp
                        )
                    }
                    Column(
                        modifier = Modifier
                            .weight(0.9f)
                            .verticalScroll(rememberScrollState()),
                        verticalArrangement = Arrangement.spacedBy(14.dp)
                    ) {
                        if (seriesCountryHr.isNotBlank() || resolvedYear.isNotBlank()) {
                            Column {
                                Text("Produkcija", color = Color(0xFF9CA3AF), fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                                Text(
                                    listOf(seriesCountryHr, resolvedYear).filter { it.isNotBlank() }.joinToString(", "),
                                    color = Color.White,
                                    fontSize = 15.sp,
                                    fontWeight = FontWeight.Bold
                                )
                            }
                        }
                        if (seriesGenreHr.isNotBlank()) {
                            Column {
                                Text("Žanr", color = Color(0xFF9CA3AF), fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                                Text(seriesGenreHr, color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                            }
                        }
                        if (seriesDirectorHr.isNotBlank()) {
                            Column {
                                Text("Autori", color = Color(0xFF9CA3AF), fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                                Text(seriesDirectorHr, color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                            }
                        }
                        if (seriesCastHr.isNotBlank()) {
                            Column {
                                Text("Uloge", color = Color(0xFF9CA3AF), fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                                Text(seriesCastHr, color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                            }
                        }
                        if (seriesAwardsHr.isNotBlank()) {
                            Column {
                                Text("Nagrade", color = Color(0xFF9CA3AF), fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                                Text(seriesAwardsHr, color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                            }
                        }
                        Spacer(modifier = Modifier.height(8.dp))
                        Box(
                            modifier = Modifier
                                .focusRequester(closeInfoFocus)
                                .background(Color(0xFF222733), RoundedCornerShape(10.dp))
                                .border(1.5.dp, Color.White.copy(alpha = 0.6f), RoundedCornerShape(10.dp))
                                .clickable { showFullInfoOverlay = false }
                                .padding(horizontal = 20.dp, vertical = 10.dp)
                        ) {
                            Text("← Povratak na epizode", color = Color.White, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                        }
                    }
                }
            }
        } else {
            LazyColumn(
                contentPadding = PaddingValues(start = 24.dp, top = 4.dp, end = 24.dp, bottom = 48.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
                modifier = Modifier
                    .fillMaxSize()
                    .padding(paddingValues)
                    .clipToBounds()
                    .throttleSeriesVerticalDpad()
            ) {
                item(key = "series_header") {
                    val heroImage = backdropUrl.ifBlank { posterUrl }
                    val firstPlayableEp = visibleEpisodes.firstOrNull()
                    val playHeroInteraction = remember { MutableInteractionSource() }
                    val isPlayHeroFocused by playHeroInteraction.collectIsFocusedAsState()
                    val infoBtnInteraction = remember { MutableInteractionSource() }
                    val isInfoBtnFocused by infoBtnInteraction.collectIsFocusedAsState()

                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(bottom = 8.dp)
                    ) {
                        Box(
                            modifier = Modifier
                                .fillMaxWidth()
                                .height(228.dp)
                                .clip(RoundedCornerShape(14.dp))
                                .background(Color(0xFF111318))
                        ) {
                            if (heroImage.isNotBlank()) {
                                val heroRequest = remember(heroImage) {
                                    ImageRequest.Builder(context)
                                        .data(heroImage)
                                        .size(1280, 720)
                                        .scale(Scale.FILL)
                                        .bitmapConfig(Bitmap.Config.RGB_565)
                                        .allowHardware(false)
                                        .build()
                                }
                                Image(
                                    painter = rememberAsyncImagePainter(heroRequest),
                                    contentDescription = series.title,
                                    modifier = Modifier.fillMaxSize(),
                                    contentScale = ContentScale.Crop,
                                    alignment = androidx.compose.ui.BiasAlignment(0.35f, -0.82f)
                                )
                            }
                            Box(
                                modifier = Modifier
                                    .fillMaxSize()
                                    .background(
                                        androidx.compose.ui.graphics.Brush.horizontalGradient(
                                            colors = listOf(
                                                Color(0xF20B0D12),
                                                Color(0xCC0B0D12),
                                                Color(0x440B0D12),
                                                Color.Transparent
                                            )
                                        )
                                    )
                            )
                            Box(
                                modifier = Modifier
                                    .fillMaxSize()
                                    .background(
                                        androidx.compose.ui.graphics.Brush.verticalGradient(
                                            colors = listOf(
                                                Color.Transparent,
                                                Color(0xAA0B0D12)
                                            )
                                        )
                                    )
                            )

                            Column(
                                modifier = Modifier
                                    .align(Alignment.BottomStart)
                                    .fillMaxWidth(0.70f)
                                    .padding(horizontal = 20.dp, vertical = 12.dp),
                                verticalArrangement = Arrangement.spacedBy(4.dp)
                            ) {
                                Text(
                                    text = series.title,
                                    color = Color.White,
                                    fontSize = 22.sp,
                                    fontWeight = FontWeight.Bold,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis
                                )
                                val seasonCountTxt = if (seasons.size == 1) "1 sezona" else "${seasons.size} sezone"
                                val metaLine = listOf(seriesGenreHr, seasonCountTxt, resolvedYear)
                                    .filter { it.isNotBlank() }
                                    .joinToString(" • ")
                                if (metaLine.isNotBlank()) {
                                    Text(
                                        text = metaLine,
                                        color = Color(0xFFD0D4DC),
                                        fontSize = 13.sp,
                                        fontWeight = FontWeight.SemiBold
                                    )
                                }
                                if (seriesDescription.isNotBlank()) {
                                    Text(
                                        text = seriesDescription,
                                        color = Color(0xFFE5E7EB),
                                        fontSize = 13.sp,
                                        lineHeight = 18.sp,
                                        maxLines = 2,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                }
                                if (seriesDirectorHr.isNotBlank()) {
                                    Text(
                                        text = "Autori: $seriesDirectorHr",
                                        color = Color(0xFFB8BDC7),
                                        fontSize = 12.sp,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                }
                                if (seriesCastHr.isNotBlank()) {
                                    Text(
                                        text = "Uloge: $seriesCastHr",
                                        color = Color(0xFFB8BDC7),
                                        fontSize = 12.sp,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                }

                                Spacer(modifier = Modifier.height(6.dp))

                                val resumeState = remember(series.identifier, seasons) {
                                    PlaybackProgressStore.getSeriesEpisodeProgress(context, series.identifier)
                                }
                                val targetSeasonIdx = resumeState?.let { st ->
                                    seasons.indexOfFirst { it.seasonNumber == st.seasonNumber }.takeIf { it >= 0 }
                                } ?: selectedSeasonIndex
                                val targetSeasonEpisodes = seasons.getOrNull(targetSeasonIdx)?.episodes ?: visibleEpisodes
                                val targetEpIdx = resumeState?.let { st ->
                                    targetSeasonEpisodes.indexOfFirst { it.episodeNumber == st.episodeNumber }.takeIf { it >= 0 }
                                } ?: 0
                                val targetEpisode = targetSeasonEpisodes.getOrNull(targetEpIdx) ?: firstPlayableEp
                                val heroPlayLabel = if (resumeState != null && targetEpisode != null) {
                                    val seCode = String.format(java.util.Locale.US, "S%02dE%02d", resumeState.seasonNumber, resumeState.episodeNumber)
                                    if (resumeState.positionMs >= 45_000L) {
                                        "Nastavi $seCode (${PlaybackProgressStore.formatShort(resumeState.positionMs)})"
                                    } else {
                                        "Gledaj $seCode"
                                    }
                                } else {
                                    "Gledaj"
                                }

                                Row(
                                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                                    verticalAlignment = Alignment.CenterVertically
                                ) {
                                    if (targetEpisode != null) {
                                        Box(
                                            modifier = Modifier
                                                .height(38.dp)
                                                .background(
                                                    color = if (isPlayHeroFocused) Color.White else Color(0xFFE6E8EC),
                                                    shape = RoundedCornerShape(10.dp)
                                                )
                                                .border(
                                                    width = if (isPlayHeroFocused) 2.5.dp else 0.dp,
                                                    color = Color.White,
                                                    shape = RoundedCornerShape(10.dp)
                                                )
                                                .clickable(interactionSource = playHeroInteraction, indication = null) {
                                                    selectedSeasonIndex = targetSeasonIdx
                                                    onEpisodeClick(targetEpisode, targetSeasonEpisodes, targetEpIdx)
                                                }
                                                .padding(horizontal = 20.dp),
                                            contentAlignment = Alignment.Center
                                        ) {
                                            Row(verticalAlignment = Alignment.CenterVertically) {
                                                Icon(
                                                    imageVector = Icons.Default.PlayArrow,
                                                    contentDescription = null,
                                                    tint = Color(0xFF0E1015),
                                                    modifier = Modifier.size(20.dp)
                                                )
                                                Spacer(modifier = Modifier.width(6.dp))
                                                Text(
                                                    text = heroPlayLabel,
                                                    color = Color(0xFF0E1015),
                                                    fontSize = 14.sp,
                                                    fontWeight = FontWeight.Bold
                                                )
                                            }
                                        }
                                        if (resumeState != null && resumeState.positionMs >= 45_000L) {
                                            Box(
                                                modifier = Modifier
                                                    .height(38.dp)
                                                    .background(
                                                        color = Color(0x88222630),
                                                        shape = RoundedCornerShape(10.dp)
                                                    )
                                                    .border(
                                                        width = 1.dp,
                                                        color = Color(0x66FFFFFF),
                                                        shape = RoundedCornerShape(10.dp)
                                                    )
                                                    .clickable {
                                                        val epKey = buildSubtitleDbKey(series.identifier, targetEpisode.fileUrl)
                                                            .ifBlank { series.identifier }
                                                        PlaybackProgressStore.clearProgress(context, epKey)
                                                        PlaybackProgressStore.saveSeriesEpisodeProgress(
                                                            context = context,
                                                            seriesIdentifier = series.identifier,
                                                            seasonNumber = targetEpisode.seasonNumber,
                                                            episodeNumber = targetEpisode.episodeNumber,
                                                            fileUrl = targetEpisode.fileUrl,
                                                            positionMs = 0L,
                                                            durationMs = 0L,
                                                            allowZeroStart = true
                                                        )
                                                        selectedSeasonIndex = targetSeasonIdx
                                                        onEpisodeClick(targetEpisode, targetSeasonEpisodes, targetEpIdx)
                                                    }
                                                    .padding(horizontal = 16.dp),
                                                contentAlignment = Alignment.Center
                                            ) {
                                                Text(
                                                    text = "↺ Ispočetka",
                                                    color = Color.White,
                                                    fontSize = 14.sp,
                                                    fontWeight = FontWeight.SemiBold
                                                )
                                            }
                                        }
                                    }

                                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                        Box(
                                            modifier = Modifier
                                                .size(38.dp)
                                                .focusRequester(favButtonFocusRequester)
                                                .background(
                                                    color = if (isFavFocused) Color(0xFF3A3F4B) else Color(0x88222630),
                                                    shape = RoundedCornerShape(10.dp)
                                                )
                                                .border(
                                                    width = if (isFavFocused) 2.dp else 1.dp,
                                                    color = if (isFavFocused) Color.White else Color.White.copy(alpha = 0.35f),
                                                    shape = RoundedCornerShape(10.dp)
                                                )
                                                .clickable(interactionSource = favInteractionSource, indication = null) {
                                                    viewModel.toggleFavorite(series)
                                                },
                                            contentAlignment = Alignment.Center
                                        ) {
                                            Icon(
                                                imageVector = if (isFavorite) Icons.Default.Favorite else Icons.Outlined.FavoriteBorder,
                                                contentDescription = "Favoriti",
                                                tint = if (isFavorite) Color.Red else Color.White,
                                                modifier = Modifier.size(20.dp)
                                            )
                                        }
                                        if (isFavFocused) {
                                            Spacer(modifier = Modifier.height(2.dp))
                                            Text(
                                                text = "Omiljeni",
                                                color = Color.White,
                                                fontSize = 10.5.sp,
                                                fontWeight = FontWeight.SemiBold,
                                                maxLines = 1
                                            )
                                        }
                                    }

                                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                        Box(
                                            modifier = Modifier
                                                .size(38.dp)
                                                .focusRequester(infoCardFocusRequester)
                                                .background(
                                                    color = if (isInfoBtnFocused) Color(0xFF3A3F4B) else Color(0x88222630),
                                                    shape = RoundedCornerShape(10.dp)
                                                )
                                                .border(
                                                    width = if (isInfoBtnFocused) 2.dp else 1.dp,
                                                    color = if (isInfoBtnFocused) Color.White else Color.White.copy(alpha = 0.35f),
                                                    shape = RoundedCornerShape(10.dp)
                                                )
                                                .clickable(interactionSource = infoBtnInteraction, indication = null) {
                                                    showFullInfoOverlay = true
                                                },
                                            contentAlignment = Alignment.Center
                                        ) {
                                            Text(
                                                text = "ⓘ",
                                                color = Color.White,
                                                fontSize = 19.sp,
                                                fontWeight = FontWeight.Bold
                                            )
                                        }
                                        if (isInfoBtnFocused) {
                                            Spacer(modifier = Modifier.height(2.dp))
                                            Text(
                                                text = "Info",
                                                color = Color.White,
                                                fontSize = 10.5.sp,
                                                fontWeight = FontWeight.SemiBold,
                                                maxLines = 1
                                            )
                                        }
                                    }
                                }
                            }
                        }

                        if (seasons.size > 1) {
                            Spacer(modifier = Modifier.height(8.dp))
                            LazyRow(
                                horizontalArrangement = Arrangement.spacedBy(10.dp),
                                modifier = Modifier.fillMaxWidth()
                            ) {
                                items(seasons.size) { index ->
                                    val season = seasons[index]
                                    SeasonChipButton(
                                        title = "${season.seasonTitle} (${season.episodes.size})",
                                        isSelected = index == selectedSeasonIndex,
                                        onClick = { selectedSeasonIndex = index }
                                    )
                                }
                            }
                        }
                    }
                }

                items(
                    count = visibleEpisodes.size,
                    key = { idx -> "${selectedSeasonIndex}_${visibleEpisodes[idx].episodeNumber}_${visibleEpisodes[idx].fileUrl}" }
                ) { idx ->
                    val episode = visibleEpisodes[idx]
                    EpisodeRowItem(episode = episode, onClick = { onEpisodeClick(episode, visibleEpisodes, idx) })
                }
            }
        }
    }
}

@Composable
private fun SeriesDetailLine(label: String, value: String) {
    if (value.isBlank()) return
    Row(modifier = Modifier.fillMaxWidth()) {
        Text(
            text = "$label: ",
            color = Color(0xFF9E9E9E),
            fontSize = 14.sp,
            fontWeight = FontWeight.SemiBold
        )
        Text(
            text = value,
            color = Color.White,
            fontSize = 14.sp,
            lineHeight = 20.sp,
            modifier = Modifier.weight(1f)
        )
    }
}

@Composable
private fun SeasonChipButton(
    title: String,
    isSelected: Boolean,
    modifier: Modifier = Modifier,
    onClick: () -> Unit
) {
    val interactionSource = remember { MutableInteractionSource() }
    val isFocused by interactionSource.collectIsFocusedAsState()

    Box(
        modifier = modifier
            .background(
                color = if (isSelected) Color.Red else if (isFocused) Color(0xFF2B2B2B) else Color(0xFF1A1A1A),
                shape = RoundedCornerShape(8.dp)
            )
            .border(
                width = if (isFocused) 3.dp else 1.dp,
                color = if (isFocused) Color.White else if (isSelected) Color.Red else Color.DarkGray,
                shape = RoundedCornerShape(8.dp)
            )
            .clickable(interactionSource = interactionSource, indication = null) { onClick() }
            .padding(horizontal = 16.dp, vertical = 10.dp),
        contentAlignment = Alignment.Center
    ) {
        Text(
            text = title,
            color = Color.White,
            fontWeight = FontWeight.Bold,
            fontSize = 14.sp
        )
    }
}

@OptIn(ExperimentalComposeUiApi::class)
@Composable
private fun EpisodeRowItem(
    episode: SeriesEpisode,
    onClick: () -> Unit
) {
    val interactionSource = remember { MutableInteractionSource() }
    val isFocused by interactionSource.collectIsFocusedAsState()

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .background(
                color = if (isFocused) Color(0xFF2A2A2A) else Color(0xFF161616),
                shape = RoundedCornerShape(10.dp)
            )
            .border(
                width = if (isFocused) 2.5.dp else 1.dp,
                color = if (isFocused) Color.White else Color.DarkGray,
                shape = RoundedCornerShape(10.dp)
            )
            .clickable(interactionSource = interactionSource, indication = null) { onClick() }
            .padding(horizontal = 14.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp)
    ) {
        Text(
            text = "${episode.episodeNumber}.",
            color = Color.Red,
            fontWeight = FontWeight.Bold,
            fontSize = 14.sp,
            modifier = Modifier.width(30.dp)
        )
        Text(
            text = episode.title,
            color = Color.White,
            fontSize = 14.sp,
            fontWeight = if (isFocused) FontWeight.Bold else FontWeight.Medium,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f)
        )
        if (episode.durationText.isNotEmpty()) {
            Text(
                text = "Trajanje: ${episode.durationText}",
                color = Color.Gray,
                fontSize = 12.sp,
                maxLines = 1
            )
        }

        Icon(
            imageVector = Icons.Default.PlayArrow,
            contentDescription = "Pokreni epizodu",
            tint = Color.White,
            modifier = Modifier.size(21.dp)
        )
    }
}
