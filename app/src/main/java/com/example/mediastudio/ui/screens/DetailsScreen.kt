package com.example.mediastudio.ui.screens

import android.graphics.Bitmap
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.focusable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.Favorite
import androidx.compose.material.icons.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.outlined.FavoriteBorder
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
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
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.rememberAsyncImagePainter
import coil.request.ImageRequest
import coil.size.Scale
import com.example.mediastudio.data.api.ArchiveMetadataModule
import com.example.mediastudio.data.api.MovieFullInfo
import com.example.mediastudio.data.api.PosterFetcher
import com.example.mediastudio.data.api.StreamPrewarmManager
import com.example.mediastudio.data.api.SupabaseCatalogItem
import com.example.mediastudio.data.api.SupabaseRepository
import com.example.mediastudio.data.api.VideoQualityOption
import com.example.mediastudio.data.model.ArchiveMovie
import com.example.mediastudio.ui.viewmodel.HomeViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLDecoder
import java.net.URLEncoder

private const val DETAILS_TMDB_API_KEY = "8265bd1679663a7ea12ac168da84d2e8"

private enum class DetailKind {
    MOVIE_OR_FEATURE_ANIM,
    SHORT_CARTOON,
    CONCERT,
    AUTHOR_COLLECTION,
    FRANCHISE_COLLECTION
}

private data class StructuredDetailSheet(
    val kind: DetailKind,
    val genre: String = "",
    val year: String = "",
    val director: String = "",
    val cast: String = "",
    val awards: String = "",
    val studio: String = "",
    val tourName: String = "",
    val bandActiveYears: String = "",
    val bandMembers: String = "",
    val franchiseTitle: String = "",
    val franchiseCountText: String = "",
    val synopsis: String = "",
    val resolvedBackdropUrl: String = ""
)

private data class TmdbMovieFullDetailsHr(
    val resolvedTmdbId: Int = 0,
    val hrTitle: String = "",
    val origTitle: String = "",
    val overviewHr: String = "",
    val releaseYear: String = "",
    val cast: String = "",
    val director: String = "",
    val backdropUrl: String = ""
)

@OptIn(ExperimentalMaterial3Api::class, ExperimentalComposeUiApi::class)
@Composable
fun DetailsScreen(
    movie: ArchiveMovie,
    viewModel: HomeViewModel,
    onPlayClick: (String) -> Unit,
    onMovieSelectFromList: ((ArchiveMovie) -> Unit)? = null,
    onBackClick: () -> Unit
) {
    val context = LocalContext.current
    var movieInfo by remember { mutableStateOf<MovieFullInfo?>(null) }
    var detailSheet by remember { mutableStateOf<StructuredDetailSheet?>(null) }
    var imageUrl by remember { mutableStateOf("") }
    var backdropUrl by remember { mutableStateOf("") }
    var runtimeText by remember { mutableStateOf("") }
    var productionCountryText by remember { mutableStateOf("") }
    var showFullInfoOverlay by remember { mutableStateOf(false) }
    var resolvedStreamUrl by remember { mutableStateOf("") }
    var isLoading by remember { mutableStateOf(true) }
    var isSupabasePreformattedList by remember { mutableStateOf(false) }
    var lastSelectedAuthorItemUrl by remember(movie.identifier) { mutableStateOf<String?>(null) }

    val backButtonFocusRequester = remember { FocusRequester() }
    val infoCardFocusRequester = remember { FocusRequester() }
    val playButtonFocusRequester = remember { FocusRequester() }
    val favButtonFocusRequester = remember { FocusRequester() }
    val firstEpisodeFocusRequester = remember { FocusRequester() }
    val selectedAuthorItemFocusRequester = remember { FocusRequester() }

    val playInteractionSource = remember { MutableInteractionSource() }
    val isPlayFocused by playInteractionSource.collectIsFocusedAsState()

    val favInteractionSource = remember { MutableInteractionSource() }
    val isFavFocused by favInteractionSource.collectIsFocusedAsState()

    val isFavorite = viewModel.favoriteMovies.collectAsState().value.any { it.identifier == movie.identifier }
    val isAuthorMode = movie.identifier.startsWith("AUTHOR|")
    val isFranchiseMode = movie.identifier.startsWith("FRANCHISE|")
    val isCollectionMode = isAuthorMode || isFranchiseMode
    val isDirectLinkMode = movie.identifier.startsWith("http")

    BackHandler {
        if (showFullInfoOverlay) {
            showFullInfoOverlay = false
        } else {
            onBackClick()
        }
    }

    LaunchedEffect(movie.identifier) {
        isLoading = true
        isSupabasePreformattedList = false
        resolvedStreamUrl = ""
        detailSheet = null

        if (isFranchiseMode) {
            val franchiseName = movie.identifier.substringAfter("FRANCHISE|")
            val sbFranchise = SupabaseRepository.getFranchises().find { it.name.equals(franchiseName, ignoreCase = true) }
            val sbFranchiseMovies = if (sbFranchise != null) {
                SupabaseRepository.loadFranchiseMoviesById(sbFranchise.id)
            } else {
                emptyList()
            }

            if (sbFranchise != null && sbFranchiseMovies.isNotEmpty()) {
                isSupabasePreformattedList = true
                imageUrl = sbFranchise.posterUrl.ifBlank {
                    sbFranchise.backdropUrl.ifBlank { viewModel.staticFranchiseImages[franchiseName].orEmpty() }
                }
                val rawDesc = sbFranchise.descriptionHr.ifBlank { movie.description.orEmpty() }
                val hrDesc = cleanWikiMarkupHr(ensureHrText(rawDesc))
                val sortedParts = sbFranchiseMovies.sortedBy { it.chronologicalOrder }
                val options = sortedParts.map { m ->
                    val label = if (m.releaseYear > 0) "${m.title} (${m.releaseYear})" else m.title
                    VideoQualityOption(
                        label = label,
                        url = m.streamUrl,
                        height = 720,
                        sizeBytes = 0L
                    )
                }
                movieInfo = MovieFullInfo(
                    qualities = options,
                    description = hrDesc,
                    year = "",
                    director = franchiseName
                )
                detailSheet = StructuredDetailSheet(
                    kind = DetailKind.FRANCHISE_COLLECTION,
                    franchiseTitle = franchiseName,
                    franchiseCountText = "${sortedParts.size} igranih filmova (kronološki poredak)",
                    synopsis = hrDesc
                )
            } else {
                imageUrl = viewModel.staticFranchiseImages[franchiseName].orEmpty()
                movieInfo = MovieFullInfo(emptyList(), "", "", franchiseName)
                detailSheet = StructuredDetailSheet(
                    kind = DetailKind.FRANCHISE_COLLECTION,
                    franchiseTitle = franchiseName,
                    synopsis = movie.description.orEmpty()
                )
            }
        } else if (isAuthorMode) {
            val authorName = movie.identifier.substringAfter("AUTHOR|")
            val sbAuthor = SupabaseRepository.getAuthors().find { it.name.equals(authorName, ignoreCase = true) }
            val sbMovies = if (sbAuthor != null) {
                SupabaseRepository.loadAuthorMoviesById(sbAuthor.id)
            } else {
                emptyList()
            }

            if (sbAuthor != null && sbMovies.isNotEmpty()) {
                isSupabasePreformattedList = true
                imageUrl = sbAuthor.photoUrl.ifBlank { viewModel.staticAuthorImages[authorName] ?: "" }
                val rawBio = sbAuthor.bioHr.ifBlank { fetchAuthorBioHr(authorName) }
                val hrBio = cleanWikiMarkupHr(ensureHrText(rawBio))
                val options = sbMovies.map { m ->
                    val label = if (m.releaseYear > 0) "${m.title} (${m.releaseYear})" else m.title
                    VideoQualityOption(
                        label = label,
                        url = m.streamUrl,
                        height = 720,
                        sizeBytes = 0L
                    )
                }
                movieInfo = MovieFullInfo(
                    qualities = options,
                    description = hrBio,
                    year = "",
                    director = authorName
                )
                detailSheet = StructuredDetailSheet(
                    kind = DetailKind.AUTHOR_COLLECTION,
                    director = authorName,
                    synopsis = hrBio
                )
            } else {
                val archiveId = viewModel.getAuthorArchiveId(authorName)
                imageUrl = viewModel.staticAuthorImages[authorName] ?: ""
                val hrBio = cleanWikiMarkupHr(ensureHrText(fetchAuthorBioHr(authorName)))
                val info = ArchiveMetadataModule.fetchMovieFullInfo(archiveId)
                movieInfo = info
                detailSheet = StructuredDetailSheet(
                    kind = DetailKind.AUTHOR_COLLECTION,
                    director = authorName,
                    synopsis = hrBio
                )
            }
        } else if (isDirectLinkMode) {
            resolvedStreamUrl = movie.identifier
            val sbMatch = SupabaseRepository.findByStreamUrl(movie.identifier)
            val sbCatalogMatch = SupabaseRepository.findCatalogItemByStreamUrl(movie.identifier)
            val displayTitle = sbCatalogMatch?.title?.ifBlank { movie.title } ?: movie.title
            val yearHint = sbCatalogMatch?.releaseYear?.takeIf { it > 0 }?.toString() ?: (movie.year ?: "")

            if (sbMatch != null) {
                imageUrl = sbMatch.first
                val dbDesc = sbMatch.second.ifBlank {
                    sbCatalogMatch?.let {
                        it.descriptionHr.ifBlank { SupabaseRepository.loadItemDescription(it.archiveId) }
                    }.orEmpty()
                }
                detailSheet = buildStructuredSheet(
                    title = displayTitle,
                    identifier = sbCatalogMatch?.archiveId ?: movie.identifier,
                    sbItem = sbCatalogMatch,
                    yearHint = yearHint,
                    directorHint = "",
                    dbDescription = dbDesc,
                    archiveFallbackDesc = ""
                )
            } else if (sbCatalogMatch != null) {
                imageUrl = sbCatalogMatch.posterUrl
                val dbDesc = sbCatalogMatch.descriptionHr.ifBlank {
                    SupabaseRepository.loadItemDescription(sbCatalogMatch.archiveId)
                }
                detailSheet = buildStructuredSheet(
                    title = displayTitle,
                    identifier = sbCatalogMatch.archiveId,
                    sbItem = sbCatalogMatch,
                    yearHint = yearHint,
                    directorHint = "",
                    dbDescription = dbDesc,
                    archiveFallbackDesc = ""
                )
            } else {
                imageUrl = PosterFetcher.fetchPoster(displayTitle, isSeries = false, movie.identifier)
                detailSheet = buildStructuredSheet(
                    title = displayTitle,
                    identifier = movie.identifier,
                    sbItem = null,
                    yearHint = yearHint,
                    directorHint = "",
                    dbDescription = "",
                    archiveFallbackDesc = ""
                )
            }
            movieInfo = null
        } else {
            val sbItem = SupabaseRepository.getCatalogItem(movie.identifier)
            if (sbItem != null) {
                resolvedStreamUrl = sbItem.streamUrl.takeIf { it.startsWith("http") } ?: ""
                backdropUrl = sbItem.backdropUrl.trim()
                val mins = sbItem.tmdbRuntime.takeIf { it > 0 } ?: sbItem.archiveRuntime
                runtimeText = if (mins > 0) {
                    val h = mins / 60
                    val m = mins % 60
                    if (h > 0) "${h} h ${m} min" else "${m} min"
                } else ""
                productionCountryText = sbItem.productionCountries.joinToString(", ")
                val rawSbPoster = sbItem.posterUrl.trim()
                val isGenericArchivePoster = rawSbPoster.isBlank() || rawSbPoster.contains("archive.org/services/img/")
                imageUrl = if (!isGenericArchivePoster) {
                    rawSbPoster
                } else {
                    PosterFetcher.fetchPoster(sbItem.title.ifBlank { movie.title }, isSeries = (sbItem.mediaType == "series"), movie.identifier)
                }
                val yearStr = if (sbItem.releaseYear > 0) sbItem.releaseYear.toString() else (movie.year ?: "")
                val matchedAuthor = if (movie.identifier.contains(",tmdb-")) {
                    val authorSlug = movie.identifier.substringBefore(",tmdb-")
                    SupabaseRepository.getAuthors()
                        .find { it.archiveId.equals(authorSlug, ignoreCase = true) }?.name ?: ""
                } else {
                    ""
                }

                // Instantni prikaz osnovnih podataka iz Supabasea bez čekanja na Archive.org!
                val initialSheet = StructuredDetailSheet(
                    kind = if (sbItem.mediaType == "concert") DetailKind.CONCERT else DetailKind.MOVIE_OR_FEATURE_ANIM,
                    genre = formatGenresHr(sbItem.genres, isGenuineExYuSource(sbItem.title, movie.identifier, sbItem.genres)),
                    year = yearStr,
                    director = matchedAuthor,
                    synopsis = sbItem.descriptionHr.takeIf { it.isNotBlank() && !needsCroatianTranslation(it) }.orEmpty()
                )
                detailSheet = initialSheet
                movieInfo = MovieFullInfo(
                    qualities = emptyList(),
                    description = initialSheet.synopsis,
                    year = yearStr,
                    director = matchedAuthor
                )
                isLoading = false

                // Paralelno učitavanje opisa iz baze i TMDB detalja za instantan prikaz
                val built = coroutineScope {
                    val descDeferred = async {
                        sbItem.descriptionHr.ifBlank {
                            SupabaseRepository.loadItemDescription(movie.identifier)
                        }
                    }
                    val sheetDeferred = async {
                        buildStructuredSheet(
                            title = sbItem.title.ifBlank { movie.title },
                            identifier = movie.identifier,
                            sbItem = sbItem,
                            yearHint = yearStr,
                            directorHint = matchedAuthor,
                            dbDescription = sbItem.descriptionHr,
                            archiveFallbackDesc = ""
                        )
                    }
                    val dbDescription = descDeferred.await()
                    val s = sheetDeferred.await()
                    if (s.synopsis.isBlank() && dbDescription.isNotBlank()) {
                        val safeDb = cleanWikiMarkupHr(ensureHrText(dbDescription))
                        s.copy(synopsis = safeDb)
                    } else {
                        s
                    }
                }
                movieInfo = MovieFullInfo(
                    qualities = emptyList(),
                    description = built.synopsis,
                    year = built.year.ifBlank { yearStr },
                    director = built.director.ifBlank { matchedAuthor }
                )
                detailSheet = built
            } else {
                imageUrl = PosterFetcher.fetchPoster(movie.title, isSeries = false, movie.identifier)
                val info = ArchiveMetadataModule.fetchMovieFullInfo(movie.identifier)
                val cleanArchiveDesc = if (info.description.startsWith("Opis za ovaj naslov")) "" else info.description
                val built = buildStructuredSheet(
                    title = movie.title,
                    identifier = movie.identifier,
                    sbItem = null,
                    yearHint = info.year,
                    directorHint = info.director,
                    dbDescription = "",
                    archiveFallbackDesc = cleanArchiveDesc
                )
                if (backdropUrl.isBlank() && built.resolvedBackdropUrl.isNotBlank()) {
                    backdropUrl = built.resolvedBackdropUrl
                }
                movieInfo = info.copy(description = built.synopsis)
                detailSheet = built
            }
        }

        if (resolvedStreamUrl.startsWith("http")) {
            StreamPrewarmManager.prewarmStreamHeader(context, resolvedStreamUrl)
        }

        isLoading = false
        delay(60L)
        try {
            val hasCollectionList = !isDirectLinkMode &&
                ((isCollectionMode && (movieInfo?.qualities?.isNotEmpty() == true)) || (movieInfo?.qualities?.size ?: 0) > 1)
            if (hasCollectionList) {
                if (lastSelectedAuthorItemUrl != null) {
                    selectedAuthorItemFocusRequester.requestFocus()
                } else {
                    firstEpisodeFocusRequester.requestFocus()
                }
            } else {
                playButtonFocusRequester.requestFocus()
            }
        } catch (_: Exception) {
        }
    }

    val showCollectionList = !isDirectLinkMode &&
        ((isCollectionMode && (movieInfo?.qualities?.isNotEmpty() == true)) || (movieInfo?.qualities?.size ?: 0) > 1)

    val baseHeaderTitle = when {
        isAuthorMode -> movie.identifier.substringAfter("AUTHOR|")
        isFranchiseMode -> movie.identifier.substringAfter("FRANCHISE|")
        else -> movie.title
    }
    val headerYear = detailSheet?.year?.takeIf { it.isNotBlank() }
        ?: movie.year?.takeIf { it.isNotBlank() && it != "0" }
        ?: ""
    val headerTitleWithYear = if (!isCollectionMode && headerYear.isNotBlank() && !baseHeaderTitle.contains(headerYear)) {
        "$baseHeaderTitle ($headerYear)"
    } else {
        baseHeaderTitle
    }

    val infoCardDownTargetFR = when {
        showCollectionList -> favButtonFocusRequester
        movieInfo != null || isDirectLinkMode -> playButtonFocusRequester
        else -> FocusRequester.Default
    }

    Scaffold(
        topBar = {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(38.dp)
                    .background(Color(0xFF0A0A0A))
                    .padding(horizontal = 14.dp)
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
                    text = when {
                        isFranchiseMode -> "Filmska franšiza"
                        isAuthorMode || showCollectionList -> "Kolekcija autora"
                        else -> "Detalji"
                    },
                    color = Color(0xFFD0D4DC),
                    fontSize = 13.5.sp,
                    fontWeight = FontWeight.SemiBold
                )
            }
        },
        containerColor = Color.Black
    ) { paddingValues ->
        if (showFullInfoOverlay) {
            val sheet = detailSheet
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
                Column(modifier = Modifier.fillMaxSize()) {
                    Text(
                        text = baseHeaderTitle,
                        color = Color.White,
                        fontSize = 24.sp,
                        fontWeight = FontWeight.Bold
                    )

                    Spacer(modifier = Modifier.height(18.dp))

                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .weight(1f),
                        horizontalArrangement = Arrangement.spacedBy(42.dp)
                    ) {
                        Column(
                            modifier = Modifier
                                .weight(1.1f)
                                .verticalScroll(rememberScrollState()),
                            verticalArrangement = Arrangement.spacedBy(10.dp)
                        ) {
                            Text(
                                text = "Kratki sadržaj",
                                color = Color(0xFF9CA3AF),
                                fontSize = 13.sp,
                                fontWeight = FontWeight.SemiBold
                            )
                            Text(
                                text = sheet?.synopsis?.ifBlank { "Opis trenutno nije dostupan." } ?: "Opis trenutno nije dostupan.",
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
                            val prodLine = listOf(productionCountryText, headerYear)
                                .filter { it.isNotBlank() }
                                .joinToString(", ")
                            if (prodLine.isNotBlank()) {
                                Column {
                                    Text("Produkcija", color = Color(0xFF9CA3AF), fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                                    Text(prodLine, color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                                }
                            }
                            if (runtimeText.isNotBlank()) {
                                Column {
                                    Text("Trajanje", color = Color(0xFF9CA3AF), fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                                    Text(runtimeText, color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                                }
                            }
                            if (!sheet?.genre.isNullOrBlank()) {
                                Column {
                                    Text("Žanr", color = Color(0xFF9CA3AF), fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                                    Text(sheet!!.genre, color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                                }
                            }
                            if (!sheet?.director.isNullOrBlank()) {
                                Column {
                                    Text("Režija", color = Color(0xFF9CA3AF), fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                                    Text(sheet!!.director, color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                                }
                            }
                            if (!sheet?.cast.isNullOrBlank()) {
                                Column {
                                    Text("Uloge", color = Color(0xFF9CA3AF), fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                                    Text(sheet!!.cast, color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                                }
                            }
                            if (!sheet?.awards.isNullOrBlank()) {
                                Column {
                                    Text("Nagrade", color = Color(0xFF9CA3AF), fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                                    Text(sheet!!.awards, color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold)
                                }
                            }
                            Spacer(modifier = Modifier.height(6.dp))
                            Box(
                                modifier = Modifier
                                    .focusRequester(closeInfoFocus)
                                    .background(Color(0xFF222733), RoundedCornerShape(10.dp))
                                    .border(1.5.dp, Color.White.copy(alpha = 0.6f), RoundedCornerShape(10.dp))
                                    .clickable { showFullInfoOverlay = false }
                                    .padding(horizontal = 20.dp, vertical = 10.dp)
                            ) {
                                Text("← Povratak na film", color = Color.White, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                            }
                        }
                    }
                }
            }
        } else {
            val rootColModifier = if (isCollectionMode || showCollectionList) {
                Modifier
                    .fillMaxSize()
                    .padding(paddingValues)
                    .clipToBounds()
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 20.dp, vertical = 6.dp)
            } else {
                Modifier
                    .fillMaxSize()
                    .padding(paddingValues)
                    .clipToBounds()
                    .padding(horizontal = 20.dp, vertical = 6.dp)
            }
            Column(
                modifier = rootColModifier,
                horizontalAlignment = Alignment.CenterHorizontally
            ) {
                if (isCollectionMode || showCollectionList) {
                    Text(
                        text = headerTitleWithYear,
                        color = Color.White,
                        fontSize = 21.sp,
                        fontWeight = FontWeight.Bold,
                        textAlign = TextAlign.Center,
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(bottom = 10.dp)
                    )
                }

                if (isLoading) {
                    Spacer(modifier = Modifier.height(20.dp))
                    CircularProgressIndicator(color = Color.Red, modifier = Modifier.size(36.dp))
                } else {
                    val sheet = detailSheet
                    val currentInfo = movieInfo

                    if (showCollectionList) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.Top,
                            horizontalArrangement = Arrangement.spacedBy(16.dp)
                        ) {
                            if (imageUrl.isNotEmpty()) {
                                val detailImageRequest = remember(imageUrl) {
                                    ImageRequest.Builder(context)
                                        .data(imageUrl)
                                        .size(240, 350)
                                        .scale(Scale.FILL)
                                        .bitmapConfig(Bitmap.Config.RGB_565)
                                        .allowHardware(false)
                                        .build()
                                }
                                Image(
                                    painter = rememberAsyncImagePainter(detailImageRequest),
                                    contentDescription = movie.title,
                                    modifier = Modifier
                                        .width(146.dp)
                                        .height(214.dp)
                                        .clip(RoundedCornerShape(11.dp))
                                        .border(1.dp, Color.White.copy(alpha = 0.28f), RoundedCornerShape(11.dp)),
                                    contentScale = ContentScale.Crop,
                                    alignment = if (isAuthorMode) Alignment.TopCenter else Alignment.Center
                                )
                            }

                            if (sheet != null) {
                                StructuredInfoCard(
                                    sheet = sheet,
                                    modifier = Modifier
                                        .weight(1f)
                                        .focusRequester(infoCardFocusRequester)
                                )
                            }
                        }

                        Spacer(modifier = Modifier.height(14.dp))

                        if (currentInfo != null) {
                            Box(
                                modifier = Modifier
                                    .fillMaxWidth(0.8f)
                                    .height(42.dp)
                                    .padding(bottom = 14.dp)
                                    .focusRequester(favButtonFocusRequester)
                                    .background(
                                        color = if (isFavFocused) Color(0xFF333333) else Color(0xFF1A1A1A),
                                        shape = RoundedCornerShape(10.dp)
                                    )
                                    .border(
                                        width = if (isFavFocused) 1.8.dp else 0.8.dp,
                                        color = if (isFavFocused) Color.White.copy(alpha = 0.88f) else Color.White.copy(alpha = 0.25f),
                                        shape = RoundedCornerShape(10.dp)
                                    )
                                    .clickable(interactionSource = favInteractionSource, indication = null) {
                                        viewModel.toggleFavorite(movie)
                                    },
                                contentAlignment = Alignment.Center
                            ) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Icon(
                                        imageVector = if (isFavorite) Icons.Default.Favorite else Icons.Outlined.FavoriteBorder,
                                        contentDescription = null,
                                        tint = if (isFavorite) Color.Red else Color.White,
                                        modifier = Modifier.size(20.dp)
                                    )
                                    Spacer(modifier = Modifier.width(6.dp))
                                    Text(
                                        text = if (isFavorite) "U FAVORITIMA" else "DODAJ U FAVORITE",
                                        fontSize = 12.sp,
                                        fontWeight = FontWeight.Bold,
                                        color = Color.White
                                    )
                                }
                            }

                            val formattedQualities = if (isSupabasePreformattedList) {
                                currentInfo.qualities.map { quality ->
                                    Triple(quality, quality.label, 0)
                                }
                            } else {
                                currentInfo.qualities.map { quality ->
                                    val decodedUrl = try {
                                        URLDecoder.decode(quality.url.substringAfterLast("/"), "UTF-8")
                                    } catch (_: Exception) {
                                        quality.label
                                    }

                                    val originalName = decodedUrl.substringBeforeLast(".")
                                    val yearMatch = Regex("\\b(19\\d{2}|20\\d{2})\\b").find(originalName)
                                    val extractedYear = yearMatch?.value ?: ""

                                    var cleanTitle = originalName.replace(Regex("(?i)(_|-|\\.)"), " ")
                                    cleanTitle = cleanTitle.replace(Regex("(?i)\\b(1080p|720p|480p|360p|240p|hevc|h264|x265|x264|mp4|mkv|aac|webrip|bluray|dvdrip|xvid|divx|brrip|web|dl|hd|sd)\\b"), "")

                                    if (extractedYear.isNotEmpty()) {
                                        cleanTitle = cleanTitle.replace(Regex("\\b$extractedYear\\b"), "")
                                    }

                                    cleanTitle = cleanTitle.replace(Regex("\\(\\s*\\)|\\[\\s*\\]"), "")
                                    cleanTitle = cleanTitle.replace(Regex("^\\s*[0-9]+[\\.\\-]?\\s*"), "")
                                    cleanTitle = cleanTitle.replace(Regex("\\s+"), " ").trim()

                                    val finalFormattedTitle = if (extractedYear.isNotEmpty() && cleanTitle.isNotEmpty()) {
                                        "$cleanTitle ($extractedYear)"
                                    } else if (cleanTitle.isNotEmpty()) {
                                        cleanTitle
                                    } else {
                                        quality.label
                                    }

                                    Triple(quality, finalFormattedTitle, extractedYear.toIntOrNull() ?: 0)
                                }.sortedByDescending { it.third }
                            }

                            formattedQualities.forEachIndexed { index, (quality, finalFormattedTitle, _) ->
                                val epInteractionSource = remember { MutableInteractionSource() }
                                val isEpFocused by epInteractionSource.collectIsFocusedAsState()
                                val directDownloadUrl = quality.url.replace("/details/", "/download/")
                                val isPreviouslySelected = lastSelectedAuthorItemUrl == directDownloadUrl
                                val focusMod = when {
                                    isPreviouslySelected -> Modifier.focusRequester(selectedAuthorItemFocusRequester)
                                    index == 0 -> Modifier.focusRequester(firstEpisodeFocusRequester)
                                    else -> Modifier
                                }

                                Box(
                                    modifier = focusMod
                                        .fillMaxWidth()
                                        .padding(vertical = 4.dp)
                                        .background(
                                            color = if (isEpFocused) Color(0xFF2E2E2E) else Color(0xFF1A1A1A),
                                            shape = RoundedCornerShape(8.dp)
                                        )
                                        .border(
                                            width = if (isEpFocused) 1.8.dp else 0.8.dp,
                                            color = if (isEpFocused) Color.White.copy(alpha = 0.88f) else Color.White.copy(alpha = 0.22f),
                                            shape = RoundedCornerShape(8.dp)
                                        )
                                        .clickable(interactionSource = epInteractionSource, indication = null) {
                                            lastSelectedAuthorItemUrl = directDownloadUrl
                                            if (onMovieSelectFromList != null) {
                                                onMovieSelectFromList(
                                                    ArchiveMovie(
                                                        identifier = directDownloadUrl,
                                                        title = finalFormattedTitle
                                                    )
                                                )
                                            }
                                        }
                                        .padding(12.dp)
                                ) {
                                    Row(verticalAlignment = Alignment.CenterVertically) {
                                        Text(
                                            text = "${index + 1}.",
                                            color = Color.Red,
                                            fontWeight = FontWeight.Bold,
                                            fontSize = 14.sp,
                                            modifier = Modifier.width(30.dp)
                                        )
                                        Column(modifier = Modifier.weight(1f).padding(end = 12.dp)) {
                                            Text(
                                                text = finalFormattedTitle,
                                                color = Color.White,
                                                fontWeight = FontWeight.Bold,
                                                fontSize = 14.sp
                                            )
                                        }
                                        Icon(
                                            Icons.Default.KeyboardArrowRight,
                                            contentDescription = "Otvori detalje",
                                            tint = Color.White,
                                            modifier = Modifier.size(20.dp)
                                        )
                                    }
                                }
                            }
                        }
                    } else if (currentInfo != null || isDirectLinkMode) {
                        val heroBackdrop = backdropUrl.ifBlank { imageUrl }
                        val infoBtnInteraction = remember { MutableInteractionSource() }
                        val isInfoBtnFocused by infoBtnInteraction.collectIsFocusedAsState()

                        Box(
                            modifier = Modifier
                                .fillMaxWidth()
                                .weight(1f)
                                .clip(RoundedCornerShape(14.dp))
                                .background(Color(0xFF0E1117))
                        ) {
                            if (heroBackdrop.isNotBlank()) {
                                val backdropReq = remember(heroBackdrop) {
                                    ImageRequest.Builder(context)
                                        .data(heroBackdrop)
                                        .size(1280, 720)
                                        .scale(Scale.FILL)
                                        .bitmapConfig(Bitmap.Config.RGB_565)
                                        .allowHardware(false)
                                        .build()
                                }
                                Image(
                                    painter = rememberAsyncImagePainter(backdropReq),
                                    contentDescription = baseHeaderTitle,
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
                                                Color(0xF50B0D12),
                                                Color(0xD80B0D12),
                                                Color(0x550B0D12),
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
                                                Color(0xB80B0D12)
                                            )
                                        )
                                    )
                            )

                            Column(
                                modifier = Modifier
                                    .align(Alignment.BottomStart)
                                    .fillMaxWidth(0.64f)
                                    .padding(horizontal = 28.dp, vertical = 26.dp),
                                verticalArrangement = Arrangement.spacedBy(8.dp)
                            ) {
                                Text(
                                    text = baseHeaderTitle,
                                    color = Color.White,
                                    fontSize = 28.sp,
                                    fontWeight = FontWeight.Bold,
                                    maxLines = 2
                                )

                                val metaSubline = listOfNotNull(
                                    sheet?.genre?.takeIf { it.isNotBlank() },
                                    runtimeText.takeIf { it.isNotBlank() },
                                    headerYear.takeIf { it.isNotBlank() }
                                ).joinToString(" • ")

                                if (metaSubline.isNotBlank()) {
                                    Text(
                                        text = metaSubline,
                                        color = Color(0xFFD5D9E2),
                                        fontSize = 13.5.sp,
                                        fontWeight = FontWeight.SemiBold
                                    )
                                }

                                val shortSynopsis = sheet?.synopsis?.trim().orEmpty()
                                if (shortSynopsis.isNotBlank()) {
                                    Text(
                                        text = shortSynopsis,
                                        color = Color(0xFFE5E7EB),
                                        fontSize = 13.5.sp,
                                        lineHeight = 19.sp,
                                        maxLines = 3
                                    )
                                }

                                val dirLine = sheet?.director?.takeIf { it.isNotBlank() }
                                if (dirLine != null) {
                                    Text(
                                        text = "Režija: $dirLine",
                                        color = Color(0xFFB8BDC7),
                                        fontSize = 12.5.sp,
                                        maxLines = 1
                                    )
                                }

                                val castLine = sheet?.cast?.takeIf { it.isNotBlank() }
                                if (castLine != null) {
                                    Text(
                                        text = "Uloge: $castLine",
                                        color = Color(0xFFB8BDC7),
                                        fontSize = 12.5.sp,
                                        maxLines = 1
                                    )
                                }

                                Spacer(modifier = Modifier.height(10.dp))

                                Row(
                                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                                    verticalAlignment = Alignment.CenterVertically
                                ) {
                                    Box(
                                        modifier = Modifier
                                            .height(44.dp)
                                            .focusRequester(playButtonFocusRequester)
                                            .background(
                                                color = if (isPlayFocused) Color.White else Color(0xFFE6E8EC),
                                                shape = RoundedCornerShape(10.dp)
                                            )
                                            .border(
                                                width = if (isPlayFocused) 2.5.dp else 0.dp,
                                                color = Color.White,
                                                shape = RoundedCornerShape(10.dp)
                                            )
                                            .clickable(interactionSource = playInteractionSource, indication = null) {
                                                if (resolvedStreamUrl.isNotEmpty()) {
                                                    onPlayClick(resolvedStreamUrl)
                                                } else if (isDirectLinkMode) {
                                                    onPlayClick(movie.identifier)
                                                } else {
                                                    onPlayClick(currentInfo?.year ?: "")
                                                }
                                            }
                                            .padding(horizontal = 22.dp),
                                        contentAlignment = Alignment.Center
                                    ) {
                                        Row(verticalAlignment = Alignment.CenterVertically) {
                                            Icon(
                                                imageVector = Icons.Default.PlayArrow,
                                                contentDescription = null,
                                                tint = Color(0xFF0E1015),
                                                modifier = Modifier.size(22.dp)
                                            )
                                            Spacer(modifier = Modifier.width(6.dp))
                                            Text(
                                                text = run {
                                                    val targetStream = resolvedStreamUrl.ifBlank {
                                                        if (isDirectLinkMode) movie.identifier else ""
                                                    }
                                                    val progressKey = buildSubtitleDbKey(movie.identifier, targetStream)
                                                        .ifBlank { movie.identifier }
                                                    val savedMs = PlaybackProgressStore.getSavedPositionMs(context, progressKey)
                                                    if (savedMs >= 45_000L) "Nastavi (${PlaybackProgressStore.formatShort(savedMs)})" else "Gledaj"
                                                },
                                                fontSize = 14.sp,
                                                fontWeight = FontWeight.Bold,
                                                color = Color(0xFF0E1015)
                                            )
                                        }
                                    }

                                    val heroRestartTargetStream = resolvedStreamUrl.ifBlank {
                                        if (isDirectLinkMode) movie.identifier else ""
                                    }
                                    val heroRestartKey = buildSubtitleDbKey(movie.identifier, heroRestartTargetStream)
                                        .ifBlank { movie.identifier }
                                    val heroRestartSavedMs = PlaybackProgressStore.getSavedPositionMs(context, heroRestartKey)
                                    if (heroRestartSavedMs >= 45_000L) {
                                        Box(
                                            modifier = Modifier
                                                .height(44.dp)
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
                                                    PlaybackProgressStore.clearProgress(context, heroRestartKey)
                                                    if (resolvedStreamUrl.isNotEmpty()) {
                                                        onPlayClick(resolvedStreamUrl)
                                                    } else if (isDirectLinkMode) {
                                                        onPlayClick(movie.identifier)
                                                    } else {
                                                        onPlayClick(currentInfo?.year ?: "")
                                                    }
                                                }
                                                .padding(horizontal = 16.dp),
                                            contentAlignment = Alignment.Center
                                        ) {
                                            Text(
                                                text = "↺ Ispočetka",
                                                fontSize = 14.sp,
                                                fontWeight = FontWeight.SemiBold,
                                                color = Color.White
                                            )
                                        }
                                    }

                                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                        Box(
                                            modifier = Modifier
                                                .size(44.dp)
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
                                                    viewModel.toggleFavorite(movie)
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
                                            Spacer(modifier = Modifier.height(3.dp))
                                            Text(
                                                text = "Omiljeni",
                                                color = Color.White,
                                                fontSize = 11.sp,
                                                fontWeight = FontWeight.SemiBold,
                                                maxLines = 1
                                            )
                                        }
                                    }

                                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                                        Box(
                                            modifier = Modifier
                                                .size(44.dp)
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
                                                fontSize = 20.sp,
                                                fontWeight = FontWeight.Bold
                                            )
                                        }
                                        if (isInfoBtnFocused) {
                                            Spacer(modifier = Modifier.height(3.dp))
                                            Text(
                                                text = "Info",
                                                color = Color.White,
                                                fontSize = 11.sp,
                                                fontWeight = FontWeight.SemiBold,
                                                maxLines = 1
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    } else if (isCollectionMode) {
                        Text(
                            text = if (isFranchiseMode) {
                                "Trenutno nema dostupnih dijelova za ovu franšizu."
                            } else {
                                "Nažalost, nismo uspjeli pronaći filmove za ovog autora u arhivi."
                            },
                            color = Color.Gray,
                            fontSize = 13.sp,
                            modifier = Modifier.padding(top = 16.dp)
                        )
                    }
                    if (isCollectionMode || showCollectionList) {
                        Spacer(modifier = Modifier.height(48.dp))
                    }
                }
            }
        }
    }
}

@Composable
private fun StructuredInfoCard(
    sheet: StructuredDetailSheet,
    modifier: Modifier = Modifier
) {
    val interactionSource = remember { MutableInteractionSource() }
    val isFocused by interactionSource.collectIsFocusedAsState()
    val cardScrollState = rememberScrollState()
    val coroutineScope = rememberCoroutineScope()

    Column(
        modifier = modifier
            .heightIn(min = 214.dp)
            .background(
                color = if (isFocused) Color(0xFF1B1B1B) else Color(0xFF141414),
                shape = RoundedCornerShape(10.dp)
            )
            .border(
                width = if (isFocused) 1.8.dp else 0.8.dp,
                color = if (isFocused) Color.White.copy(alpha = 0.88f) else Color.White.copy(alpha = 0.18f),
                shape = RoundedCornerShape(10.dp)
            )
            .focusable(interactionSource = interactionSource)
            .padding(horizontal = 14.dp, vertical = 11.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        when (sheet.kind) {
            DetailKind.SHORT_CARTOON -> {
                DetailMetaLine(label = "Godina proizvodnje", value = sheet.year)
                DetailMetaLine(label = "Studio proizvodnje", value = sheet.studio)
                DetailMetaLine(label = "Žanr", value = sheet.genre)
            }

            DetailKind.CONCERT -> {
                val hasConcertSection = sheet.year.isNotBlank() || sheet.tourName.isNotBlank()
                val hasBandSection = sheet.genre.isNotBlank() || sheet.bandActiveYears.isNotBlank() || sheet.bandMembers.isNotBlank()

                if (hasConcertSection) {
                    Text(
                        text = "Podaci o koncertu",
                        color = Color(0xFFFF5252),
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold
                    )
                    DetailMetaLine(label = "Godina", value = sheet.year)
                    DetailMetaLine(label = "Naziv turneje", value = sheet.tourName)
                }

                if (hasBandSection) {
                    if (hasConcertSection) {
                        Spacer(modifier = Modifier.height(3.dp))
                    }
                    Text(
                        text = "Podaci o bendu",
                        color = Color(0xFFFF5252),
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold
                    )
                    DetailMetaLine(label = "Žanr", value = sheet.genre)
                    DetailMetaLine(label = "Djelovanje", value = sheet.bandActiveYears)
                    DetailMetaLine(label = "Članovi", value = sheet.bandMembers)
                }
            }

            DetailKind.MOVIE_OR_FEATURE_ANIM -> {
                DetailMetaLine(label = "Žanr", value = sheet.genre)
                DetailMetaLine(label = "Godina proizvodnje", value = sheet.year)
                DetailMetaLine(label = "Glavni glumci", value = sheet.cast)
                DetailMetaLine(label = "Redatelj", value = sheet.director)
                DetailMetaLine(label = "Nagrade", value = sheet.awards)
            }

            DetailKind.AUTHOR_COLLECTION -> {
                DetailMetaLine(label = "Autor", value = sheet.director)
            }

            DetailKind.FRANCHISE_COLLECTION -> {
                DetailMetaLine(label = "Franšiza", value = sheet.franchiseTitle)
                DetailMetaLine(label = "Sadržaj", value = sheet.franchiseCountText)
            }
        }

        if (sheet.synopsis.isNotBlank()) {
            Spacer(modifier = Modifier.height(3.dp))
            Divider(color = Color(0xFF262626))
            Spacer(modifier = Modifier.height(3.dp))
            Text(
                text = when (sheet.kind) {
                    DetailKind.AUTHOR_COLLECTION -> "Biografija"
                    DetailKind.FRANCHISE_COLLECTION -> "O franšizi"
                    else -> "Kratki sadržaj"
                },
                color = Color(0xFFFF5252),
                fontSize = 12.sp,
                fontWeight = FontWeight.Bold
            )
            Text(
                text = sheet.synopsis,
                color = Color(0xFFDDDDDD),
                fontSize = 12.5.sp,
                lineHeight = 18.sp
            )
        }
    }
}

@Composable
private fun DetailMetaLine(label: String, value: String) {
    if (value.isBlank()) return
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.Top
    ) {
        Text(
            text = "$label: ",
            color = Color(0xFF9E9E9E),
            fontSize = 12.sp,
            fontWeight = FontWeight.SemiBold
        )
        Text(
            text = value,
            color = Color.White,
            fontSize = 12.sp,
            lineHeight = 17.sp,
            modifier = Modifier.weight(1f)
        )
    }
}

private fun translateGenreToCroatian(rawGenre: String): String {
    val g = rawGenre.trim()
    if (g.isEmpty()) return ""
    return when (g.lowercase()) {
        "action", "action & adventure" -> "Akcija i avantura"
        "adventure" -> "Avantura"
        "animation", "animated", "cartoon", "cartoons" -> "Animirani"
        "comedy" -> "Komedija"
        "crime" -> "Krimi"
        "documentary" -> "Dokumentarni"
        "drama" -> "Drama"
        "family" -> "Obiteljski"
        "fantasy" -> "Fantazija"
        "history" -> "Povijesni"
        "horror" -> "Horor"
        "music", "musical", "concert" -> "Glazba i koncerti"
        "mystery" -> "Misterija"
        "romance" -> "Romantični"
        "science fiction", "sci-fi" -> "Znanstvena fantastika"
        "thriller" -> "Triler"
        "war" -> "Ratni"
        "western" -> "Vestern"
        "rock" -> "Rock"
        "metal", "heavy metal" -> "Metal"
        "punk" -> "Punk"
        "pop" -> "Pop"
        "jazz" -> "Jazz"
        "blues" -> "Blues"
        "classical" -> "Klasična glazba"
        else -> g
    }
}

private fun formatGenresHr(genres: List<String>, allowExYuTag: Boolean): String {
    val cleaned = genres
        .map { it.trim() }
        .filter { g ->
            g.isNotBlank() &&
                !g.startsWith("18+") &&
                (allowExYuTag || !g.equals("Ex-Yu crtići", ignoreCase = true))
        }
        .map { translateGenreToCroatian(it) }
        .distinct()
    return cleaned.joinToString(", ")
}

private fun extractYearHr(yearHint: String, title: String, identifier: String): String {
    val direct = yearHint.trim().takeIf { it.matches(Regex("\\b(19\\d{2}|20\\d{2})\\b")) }
    if (direct != null) return direct
    val fromTitle = Regex("\\b(19\\d{2}|20\\d{2})\\b").find(title)?.groupValues?.get(1)
    if (fromTitle != null) return fromTitle
    return Regex("\\b(19\\d{2}|20\\d{2})\\b").find(identifier)?.groupValues?.get(1).orEmpty()
}

private fun cleanWikiMarkupHr(text: String): String {
    if (text.isBlank()) return ""
    return text
        .replace(Regex("={2,}\\s*[^=]+\\s*={2,}"), " ")
        .replace(Regex("https?://\\S+"), "")
        .replace(Regex("(?i)\\b(?:follow|twitter\\.com|facebook\\.com|instagram\\.com|vimeo\\.com|uploader|upload date)\\b[^\\n]*"), " ")
        .replace(Regex("\\s{2,}"), " ")
        .trim()
}

private fun extractAwardsFromTextHr(text: String): String {
    if (text.isBlank()) return ""
    val cleaned = cleanWikiMarkupHr(text)
    val awardKeywords = listOf(
        "oscar", "academy award", "zlatna palma", "palme d'or", "zlatni lav", "golden lion",
        "zlatni medvjed", "golden bear", "zlatna arena", "vladimir nazor", "emmy",
        "bafta", "zlatni globus", "golden globe", "saturn", "nagradu",
        "nagrađen", "nagrađena", "nominiran", "nominirana", "osvojio je", "osvojila je"
    )
    val roleLikeWords = listOf(" kao ", " glas ", " uloga ", " uloge ", " sinkroniz", "je jedna od nagrada", "dodjeljuje akademija")

    val hits = cleaned.split(Regex("(?<=[.!?])\\s+"))
        .map { it.trim() }
        .filter { s ->
            val sl = s.lowercase()
            awardKeywords.any { kw -> sl.contains(kw) } &&
                !roleLikeWords.any { rw -> sl.contains(rw) }
        }
        .distinct()

    return hits.take(2).joinToString(" ")
}

private fun extractStudioFromTextHr(title: String, identifier: String, desc: String, genres: List<String>): String {
    val combined = "$title $identifier $desc ${genres.joinToString(" ")}".lowercase()
    val knownStudios = listOf(
        "Zagreb Film" to listOf("zagreb film"),
        "Walt Disney" to listOf("walt disney", "disney"),
        "Pixar" to listOf("pixar"),
        "Warner Bros." to listOf("warner bros", "looney tunes", "merrie melodies"),
        "MGM" to listOf("mgm", "metro-goldwyn-mayer", "tom and jerry"),
        "Fleischer Studios" to listOf("fleischer", "popeye", "betty boop"),
        "Universal" to listOf("universal", "woody woodpecker"),
        "Studio Ghibli" to listOf("ghibli")
    )
    for ((studioHr, keys) in knownStudios) {
        if (keys.any { combined.contains(it) }) return studioHr
    }
    return ""
}

private fun extractTourFromTextHr(title: String, desc: String): String {
    val patterns = listOf(
        Regex("(?i)(?:naziv\\s+turneje|turneja|svjetska\\s+turneja|tour)\\s*[:\\-–]?\\s*([A-ZČĆŽŠĐ0-9][^\\n.;]{2,60})")
    )
    for (p in patterns) {
        val m = p.find("$title\n$desc")
        if (m != null) {
            val candidate = m.groupValues[1].trim()
            if (candidate.length >= 3 && !candidate.lowercase().startsWith("nije")) {
                return candidate
            }
        }
    }
    return ""
}

private fun extractBandActiveFromTextHr(desc: String): String {
    val m = Regex("(?i)(?:djelovanje|aktivan|aktivni|djeluje|djelovali|osnovan(?:i|a)?\\s+\\d{4})[^\\n.]{0,45}").find(desc)
    return m?.value?.trim().orEmpty()
}

private fun extractBandMembersFromTextHr(desc: String): String {
    val m = Regex("(?i)(?:članovi|članovi benda|postava|members)\\s*[:\\-–]?\\s*([^\\n.]{4,140})").find(desc)
    return m?.groupValues?.get(1)?.trim().orEmpty()
}

private fun extractCastFromTextHr(desc: String): String {
    val cleaned = cleanWikiMarkupHr(desc)
    val explicitMatch = Regex("(?i)(?:glavne uloge|glavni glumci|uloge|glume|starring|cast)\\s*[:\\-–]?\\s*([^\\n.]{4,180})").find(cleaned)
    if (explicitMatch != null) {
        return explicitMatch.groupValues[1].trim()
    }
    val voiceLines = cleaned.split(Regex("[\\n]+"))
        .map { it.trim() }
        .filter { line ->
            val ll = line.lowercase()
            ll.contains(" kao ") && ll.length in 6..90 && !ll.contains("nagrada") && !ll.contains("oscar")
        }
        .take(5)
    if (voiceLines.isNotEmpty()) {
        return voiceLines.joinToString(", ")
    }
    return ""
}

private fun isGenuineExYuSource(title: String, identifier: String, genres: List<String>): Boolean {
    val blob = "$title $identifier ${genres.joinToString(" ")}".lowercase()
    val exYuTokens = listOf(
        "zagreb film", "jadran film", "avala film", "centar film", "sutjeska film",
        "bosna film", "vardar film", "croatia film", "yugoslavia", "jugoslavija",
        "baltazar", "balthazar", "šegrt hlapić", "segrt hlapic", "čudesna šuma",
        "cudesna suma", "čarobnjakov šešir", "carobnjakov sesir", "surogat",
        "ko to tamo peva", "maratonci", "balkanski špijun", "tko pjeva zlo ne misli",
        "vlak u snijegu", "družba pere kvržice", "bitka na neretvi", "valter brani sarajevo"
    )
    return exYuTokens.any { blob.contains(it) }
}

private suspend fun fetchTmdbMovieFullDetailsHr(tmdbId: Int, title: String, yearStr: String): TmdbMovieFullDetailsHr = withContext(Dispatchers.IO) {
    try {
        var resolvedId = tmdbId
        if (resolvedId <= 0) {
            val cleanTitle = title.replace(Regex("\\(\\d{4}\\)"), "").trim()
            if (cleanTitle.length >= 2) {
                val encodedQ = URLEncoder.encode(cleanTitle, "UTF-8")
                val yearParam = yearStr.toIntOrNull()?.takeIf { it > 1880 }?.let { "&year=$it" } ?: ""
                val searchUrl = "https://api.themoviedb.org/3/search/movie?api_key=$DETAILS_TMDB_API_KEY&query=$encodedQ$yearParam&language=hr-HR"
                val conn = URL(searchUrl).openConnection() as HttpURLConnection
                conn.connectTimeout = 2500
                conn.readTimeout = 2500
                val obj = JSONObject(conn.inputStream.bufferedReader().use { it.readText() })
                val first = obj.optJSONArray("results")?.optJSONObject(0)
                resolvedId = first?.optInt("id", 0) ?: 0
            }
        }
        if (resolvedId <= 0) return@withContext TmdbMovieFullDetailsHr()

        val hrUrl = "https://api.themoviedb.org/3/movie/$resolvedId?api_key=$DETAILS_TMDB_API_KEY&language=hr-HR&append_to_response=credits"
        val hrConn = URL(hrUrl).openConnection() as HttpURLConnection
        hrConn.connectTimeout = 2500
        hrConn.readTimeout = 2500
        val hrObj = JSONObject(hrConn.inputStream.bufferedReader().use { it.readText() })

        val hrTitle = hrObj.optString("title", "").trim()
        val origTitle = hrObj.optString("original_title", "").trim()
        var overviewHr = hrObj.optString("overview", "").trim()
        val relDate = hrObj.optString("release_date", "").trim()
        val relYear = if (relDate.length >= 4) relDate.substring(0, 4) else ""
        val backdropPath = hrObj.optString("backdrop_path", "").trim()
        val resolvedBackdrop = if (backdropPath.startsWith("/")) {
            "https://image.tmdb.org/t/p/w1280$backdropPath"
        } else {
            ""
        }

        if (overviewHr.isBlank()) {
            val enUrl = "https://api.themoviedb.org/3/movie/$resolvedId?api_key=$DETAILS_TMDB_API_KEY&language=en-US"
            val enConn = URL(enUrl).openConnection() as HttpURLConnection
            enConn.connectTimeout = 2500
            enConn.readTimeout = 2500
            val enObj = JSONObject(enConn.inputStream.bufferedReader().use { it.readText() })
            val enOverview = enObj.optString("overview", "").trim()
            if (enOverview.isNotBlank()) {
                overviewHr = translateToCroatian(enOverview)
            }
        } else {
            overviewHr = ensureHrText(overviewHr)
        }

        val creditsObj = hrObj.optJSONObject("credits")
        val castArr = creditsObj?.optJSONArray("cast")
        val castNames = mutableListOf<String>()
        if (castArr != null) {
            for (i in 0 until minOf(castArr.length(), 6)) {
                val name = castArr.optJSONObject(i)?.optString("name", "")?.trim().orEmpty()
                if (name.isNotBlank() && name !in castNames) {
                    castNames.add(name)
                }
            }
        }

        val crewArr = creditsObj?.optJSONArray("crew")
        val directorNames = mutableListOf<String>()
        if (crewArr != null) {
            for (i in 0 until crewArr.length()) {
                val crewObj = crewArr.optJSONObject(i) ?: continue
                if (crewObj.optString("job", "") == "Director") {
                    val dName = crewObj.optString("name", "").trim()
                    if (dName.isNotBlank() && dName !in directorNames) {
                        directorNames.add(dName)
                    }
                }
            }
        }

        TmdbMovieFullDetailsHr(
            resolvedTmdbId = resolvedId,
            hrTitle = hrTitle,
            origTitle = origTitle,
            overviewHr = overviewHr,
            releaseYear = relYear,
            cast = castNames.joinToString(", "),
            director = directorNames.joinToString(", "),
            backdropUrl = resolvedBackdrop
        )
    } catch (_: Exception) {
        TmdbMovieFullDetailsHr()
    }
}

private suspend fun buildStructuredSheet(
    title: String,
    identifier: String,
    sbItem: SupabaseCatalogItem?,
    yearHint: String,
    directorHint: String,
    dbDescription: String,
    archiveFallbackDesc: String
): StructuredDetailSheet = withContext(Dispatchers.IO) {
    val genresList = sbItem?.genres.orEmpty()
    val allowExYuTag = isGenuineExYuSource(title, identifier, genresList)
    val genreHr = formatGenresHr(genresList, allowExYuTag)
    var yearHr = extractYearHr(yearHint, title, identifier)
    val lowerBlob = "${title.lowercase()} ${identifier.lowercase()} ${genresList.joinToString(" ").lowercase()}"

    val isConcert = sbItem?.mediaType == "concert" ||
        lowerBlob.contains("concert") || lowerBlob.contains("koncert") ||
        lowerBlob.contains("live aid") || lowerBlob.contains("vhsconcerts")

    val isShortCartoon = !isConcert && (
        genresList.any { g ->
            g.equals("Klasični crtići", ignoreCase = true) ||
                g.equals("Disney kratki crtići", ignoreCase = true)
        } || (
            sbItem?.mediaType == "movie" &&
                sbItem.archiveRuntime in 1..39 &&
                (genresList.any { it.contains("crtić", true) || it.contains("animir", true) } ||
                    lowerBlob.contains("cartoon") || lowerBlob.contains("crtić"))
            )
        )

    val kind = when {
        isConcert -> DetailKind.CONCERT
        isShortCartoon -> DetailKind.SHORT_CARTOON
        else -> DetailKind.MOVIE_OR_FEATURE_ANIM
    }

    val tmdbDetails = if (!isConcert) {
        fetchTmdbMovieFullDetailsHr(sbItem?.tmdbId ?: 0, title, yearHr)
    } else {
        TmdbMovieFullDetailsHr()
    }
    if (yearHr.isBlank() && tmdbDetails.releaseYear.isNotBlank()) {
        yearHr = tmdbDetails.releaseYear
    }

    val wikiTitlesToTry = listOf(tmdbDetails.hrTitle, title, tmdbDetails.origTitle)
        .map { it.replace(Regex("\\(\\d{4}\\)"), "").trim() }
        .filter { it.isNotBlank() }
        .distinct()

    // Ako TMDB već ima hrvatski kratki sadržaj, preskoči višestruke Wikipedia HTTP upite radi brzine
    val wikiRaw = if (!isConcert) {
        if (tmdbDetails.overviewHr.isBlank()) {
            fetchMoviePlotHr(wikiTitlesToTry, yearHr.toIntOrNull() ?: 0)
        } else {
            ""
        }
    } else {
        fetchWikiTextHr(wikiTitlesToTry.firstOrNull().orEmpty())
    }
    val wikiHr = cleanWikiMarkupHr(ensureHrText(wikiRaw))

    val dbDescHr = cleanWikiMarkupHr(ensureHrText(dbDescription))
    val archiveDescHr = cleanWikiMarkupHr(ensureHrText(archiveFallbackDesc))

    val tmdbOverviewHr = cleanWikiMarkupHr(ensureHrText(tmdbDetails.overviewHr))
    val safeDbHr = dbDescHr.takeIf { it.isNotBlank() }.orEmpty()
    var synopsisHr = tmdbOverviewHr
        .ifBlank { wikiHr }
        .ifBlank { safeDbHr }
        .ifBlank { archiveDescHr }
    if (synopsisHr.isNotBlank() && needsCroatianTranslation(synopsisHr)) {
        synopsisHr = cleanWikiMarkupHr(translateToCroatian(synopsisHr))
    }

    val combinedMetaSource = listOf(wikiHr, dbDescHr)
        .filter { it.isNotBlank() }
        .joinToString("\n")

    var directorHr = ensureHrText(directorHint)
    if (directorHr.isBlank() && tmdbDetails.director.isNotBlank()) {
        directorHr = tmdbDetails.director
    }
    val castHr = tmdbDetails.cast.ifBlank { extractCastFromTextHr(combinedMetaSource) }
    val awardsHr = extractAwardsFromTextHr(wikiHr)
    val studioHr = extractStudioFromTextHr(title, identifier, combinedMetaSource, genresList)
    val tourHr = extractTourFromTextHr(title, combinedMetaSource)
    var activeHr = extractBandActiveFromTextHr(combinedMetaSource)
    var membersHr = extractBandMembersFromTextHr(combinedMetaSource)

    if (directorHr.isBlank() && kind == DetailKind.MOVIE_OR_FEATURE_ANIM && wikiHr.isNotBlank()) {
        val dirMatch = Regex("(?i)(?:redatelj|režirao|režirala|director)\\s*[:\\-–]?\\s*([A-ZČĆŽŠĐ][a-zčćžšđ]+(?:\\s+[A-ZČĆŽŠĐ][a-zčćžšđ]+){1,2})").find(wikiHr)
        directorHr = dirMatch?.groupValues?.get(1)?.trim().orEmpty()
    }

    if (kind == DetailKind.CONCERT) {
        val cleanTitle = title.replace(Regex("\\(\\d{4}\\)"), "").trim()
        val artistPart = cleanTitle.substringBefore(" - ").trim()
        if (artistPart.isNotBlank() && !artistPart.equals(cleanTitle, ignoreCase = true)) {
            val artistWiki = cleanWikiMarkupHr(ensureHrText(fetchAuthorBioHr(artistPart)))
            if (activeHr.isBlank()) activeHr = extractBandActiveFromTextHr(artistWiki)
            if (membersHr.isBlank()) membersHr = extractBandMembersFromTextHr(artistWiki)
            if (synopsisHr.isBlank() && artistWiki.isNotBlank()) {
                synopsisHr = artistWiki.take(750)
            }
        }
    }

    StructuredDetailSheet(
        kind = kind,
        genre = genreHr,
        year = yearHr,
        director = directorHr,
        cast = castHr,
        awards = awardsHr,
        studio = studioHr,
        tourName = tourHr,
        bandActiveYears = activeHr,
        bandMembers = membersHr,
        synopsis = synopsisHr,
        resolvedBackdropUrl = tmdbDetails.backdropUrl
    )
}

private fun needsCroatianTranslation(text: String): Boolean {
    val trimmed = text.trim()
    if (trimmed.length < 12) return false
    val padded = " ${trimmed.lowercase()} "

    val foreignMarkers = listOf(
        " the ", " and ", " with ", " from ", " into ", " their ", " his ", " her ",
        " which ", " while ", " after ", " before ", " through ", " against ", " about ",
        " when ", " where ", " who ", " whom ", " whose ", " story ", " film ", " directed by ",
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

private suspend fun ensureHrText(text: String): String {
    val trimmed = text.trim()
    if (trimmed.isBlank()) return ""
    return if (needsCroatianTranslation(trimmed)) translateToCroatian(trimmed) else trimmed
}

private suspend fun queryWikipediaExtract(lang: String, titleQuery: String, introOnly: Boolean): String = withContext(Dispatchers.IO) {
    try {
        val encoded = URLEncoder.encode(titleQuery, "UTF-8")
        val introParam = if (introOnly) "&exintro=1" else ""
        val url = URL("https://$lang.wikipedia.org/w/api.php?action=query&titles=$encoded&prop=extracts$introParam&explaintext=1&format=json&redirects=1")
        val conn = url.openConnection() as HttpURLConnection
        conn.setRequestProperty("User-Agent", "Mozilla/5.0")
        conn.connectTimeout = 5000
        conn.readTimeout = 5000
        val json = JSONObject(conn.inputStream.bufferedReader().use { it.readText() })
        val pages = json.getJSONObject("query").getJSONObject("pages")
        val pageId = pages.keys().next()
        if (pageId != "-1") {
            val extract = pages.getJSONObject(pageId).optString("extract").trim()
            if (extract.length > 35) return@withContext extract
        }
    } catch (_: Exception) {
    }
    ""
}

private suspend fun searchWikipediaTitle(lang: String, searchQuery: String, expectedWords: Set<String> = emptySet()): String = withContext(Dispatchers.IO) {
    try {
        val encoded = URLEncoder.encode(searchQuery, "UTF-8")
        val url = URL("https://$lang.wikipedia.org/w/api.php?action=query&list=search&srsearch=$encoded&srlimit=3&format=json")
        val conn = url.openConnection() as HttpURLConnection
        conn.setRequestProperty("User-Agent", "Mozilla/5.0")
        conn.connectTimeout = 5000
        conn.readTimeout = 5000
        val json = JSONObject(conn.inputStream.bufferedReader().use { it.readText() })
        val results = json.optJSONObject("query")?.optJSONArray("search") ?: return@withContext ""
        for (i in 0 until results.length()) {
            val hitTitle = results.optJSONObject(i)?.optString("title", "")?.trim().orEmpty()
            if (hitTitle.isBlank()) continue
            if (expectedWords.isNotEmpty()) {
                val hitWords = hitTitle.lowercase().replace(Regex("[^\\p{L}\\p{N}\\s]"), " ")
                    .split(Regex("\\s+")).filter { it.length >= 3 }.toSet()
                if ((expectedWords intersect hitWords).isEmpty()) continue
            }
            return@withContext hitTitle
        }
        ""
    } catch (_: Exception) {
        ""
    }
}

private suspend fun fetchMoviePlotHr(titlesToTry: List<String>, year: Int): String = withContext(Dispatchers.IO) {
    val candidates = buildList {
        for (raw in titlesToTry) {
            val clean = raw.replace(Regex("\\(\\d{4}\\)"), "").trim()
            if (clean.isBlank()) continue
            if (year > 0) add("$clean ($year film)")
            add("$clean (film)")
            add(clean)
        }
    }.distinct()

    for (q in candidates) {
        val extract = queryWikipediaExtract("hr", q, introOnly = true)
        if (extract.isNotEmpty()) return@withContext extract.take(1000)
    }

    for (raw in titlesToTry.take(2)) {
        val clean = raw.replace(Regex("\\(\\d{4}\\)"), "").trim()
        if (clean.length < 3) continue
        val expectedWords = clean.lowercase().replace(Regex("[^\\p{L}\\p{N}\\s]"), " ")
            .split(Regex("\\s+")).filter { it.length >= 3 }.toSet()
        val searchTerm = if (year > 0) "\"$clean\" $year film" else "\"$clean\" film"
        val foundTitle = searchWikipediaTitle("hr", searchTerm, expectedWords)
        if (foundTitle.isNotBlank()) {
            val extract = queryWikipediaExtract("hr", foundTitle, introOnly = true)
            if (extract.isNotEmpty()) return@withContext extract.take(1000)
        }
    }

    for (q in candidates) {
        val extract = queryWikipediaExtract("en", q, introOnly = true)
        if (extract.isNotEmpty()) return@withContext translateToCroatian(extract.take(1000))
    }

    ""
}

private suspend fun fetchAuthorBioHr(queryTitle: String): String = withContext(Dispatchers.IO) {
    val searchName = if (queryTitle == "PTA Filmography") "Paul Thomas Anderson" else queryTitle.trim()
    if (searchName.isBlank()) return@withContext ""

    val hrDirect = queryWikipediaExtract("hr", searchName, introOnly = false)
    if (hrDirect.isNotEmpty()) return@withContext hrDirect.take(1800)

    val hrSearchedTitle = searchWikipediaTitle("hr", searchName)
    if (hrSearchedTitle.isNotBlank()) {
        val hrSearchedExtract = queryWikipediaExtract("hr", hrSearchedTitle, introOnly = false)
        if (hrSearchedExtract.isNotEmpty()) return@withContext hrSearchedExtract.take(1800)
    }

    val enDirect = queryWikipediaExtract("en", searchName, introOnly = false)
    if (enDirect.isNotEmpty()) return@withContext translateToCroatian(enDirect.take(1500))

    ""
}

private suspend fun fetchWikiTextHr(queryTitle: String): String = withContext(Dispatchers.IO) {
    val clean = queryTitle.replace(Regex("\\(\\d{4}\\)"), "").trim()
    if (clean.isBlank()) return@withContext ""

    val hrDirect = queryWikipediaExtract("hr", clean, introOnly = false)
    if (hrDirect.isNotEmpty()) return@withContext hrDirect.take(1600)

    val enDirect = queryWikipediaExtract("en", clean, introOnly = false)
    if (enDirect.isNotEmpty()) return@withContext translateToCroatian(enDirect.take(1400))

    ""
}

private suspend fun translateToCroatian(text: String): String = withContext(Dispatchers.IO) {
    if (text.isBlank()) return@withContext ""
    try {
        val normalized = text
            .replace("\r\n", "\n")
            .replace(Regex("\\n+"), ". ")
            .replace(Regex("\\.\\s*\\."), ".")
            .take(1600)
        val sentences = normalized.split(Regex("(?<=[.!?])\\s+"))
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
        translatedBuilder.toString().trim().ifBlank { text }
    } catch (_: Exception) {
        text
    }
}

@Composable
private fun TvHighlightIconButton(
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    contentDescription: String?,
    content: @Composable () -> Unit
) {
    val interactionSource = remember { MutableInteractionSource() }
    val isFocused by interactionSource.collectIsFocusedAsState()

    Box(
        modifier = modifier
            .size(28.dp)
            .background(
                color = if (isFocused) Color.Red else Color.Transparent,
                shape = RoundedCornerShape(8.dp)
            )
            .border(
                width = if (isFocused) 1.8.dp else 0.dp,
                color = if (isFocused) Color.White.copy(alpha = 0.88f) else Color.Transparent,
                shape = RoundedCornerShape(8.dp)
            )
            .clickable(interactionSource = interactionSource, indication = null) { onClick() },
        contentAlignment = Alignment.Center
    ) {
        content()
    }
}
    
