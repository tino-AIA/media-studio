package com.example.mediastudio.ui.screens

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.focusGroup
import androidx.compose.foundation.focusable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.itemsIndexed
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.composed
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Brush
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
import coil.Coil
import coil.compose.SubcomposeAsyncImage
import coil.request.ImageRequest
import coil.size.Scale
import com.example.mediastudio.data.api.ArchiveMetadataService
import com.example.mediastudio.data.api.SupabaseRepository
import com.example.mediastudio.data.model.ArchiveMovie
import com.example.mediastudio.ui.viewmodel.HomeViewModel
import com.example.mediastudio.ui.viewmodel.RatedMovie

private fun Modifier.throttleGenreVerticalDpad(minIntervalMs: Long = 105L): Modifier = composed {
    var lastVerticalMoveMs by remember { mutableStateOf(0L) }
    this.onPreviewKeyEvent { event ->
        if (event.type == KeyEventType.KeyDown &&
            (event.key == Key.DirectionDown || event.key == Key.DirectionUp)
        ) {
            val now = android.os.SystemClock.uptimeMillis()
            if (now - lastVerticalMoveMs < minIntervalMs) {
                true
            } else {
                lastVerticalMoveMs = now
                false
            }
        } else {
            false
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun GenreScreen(
    viewModel: HomeViewModel,
    onMovieClick: (ArchiveMovie) -> Unit,
    onBackClick: () -> Unit
) {
    val selectedGenre by viewModel.selectedGenre.collectAsState()
    val adultSubFilter by viewModel.adultSubFilter.collectAsState()
    val movies by viewModel.genreMovies.collectAsState()
    val isLoading by viewModel.isGenreLoading.collectAsState()
    val currentPage by viewModel.currentGenrePage.collectAsState()
    val totalPages by viewModel.totalGenrePages.collectAsState()
    val totalCount by viewModel.totalGenreMoviesCount.collectAsState()
    val lastFocusedMovieId by viewModel.lastFocusedMovieId.collectAsState()

    val isSeries = selectedGenre?.isSeriesCategory == true
    val isAdult = selectedGenre?.isAdultCategory == true
    val isTimeMachine = selectedGenre?.isTimeMachineCategory == true
    val timeMachineDecade by viewModel.timeMachineDecade.collectAsState()
    val decadeTabs = remember {
        listOf(
            "ALL" to "Sve",
            "60-e" to "60-e",
            "50-e" to "50-e",
            "40-e" to "40-e",
            "30-e" to "30-e",
            "SILENT" to "Nijemi film"
        )
    }
    val decadeFocusRequesters = remember { List(6) { FocusRequester() } }
    val gridState = rememberLazyGridState(
        initialFirstVisibleItemIndex = viewModel.savedGenreScrollIndex,
        initialFirstVisibleItemScrollOffset = viewModel.savedGenreScrollOffset
    )
    val context = LocalContext.current

    val backBtnFR = remember { FocusRequester() }
    val softTabFR = remember { FocusRequester() }
    val hardTabFR = remember { FocusRequester() }
    val firstItemFocusRequester = remember { FocusRequester() }
    val returningItemFocusRequester = remember { FocusRequester() }
    var targetPageForFirstFocus by remember { mutableStateOf<Int?>(null) }
    var hasRestoredInitialFocus by remember { mutableStateOf(false) }

    LaunchedEffect(gridState.firstVisibleItemIndex, gridState.firstVisibleItemScrollOffset) {
        if (movies.isNotEmpty()) {
            viewModel.savedGenreScrollIndex = gridState.firstVisibleItemIndex
            viewModel.savedGenreScrollOffset = gridState.firstVisibleItemScrollOffset
        }
    }

    LaunchedEffect(isLoading, currentPage, movies.size) {
        if (!isLoading && movies.isNotEmpty()) {
            val targetPage = targetPageForFirstFocus
            if (targetPage != null && currentPage == targetPage) {
                targetPageForFirstFocus = null
                try {
                    gridState.scrollToItem(0)
                    firstItemFocusRequester.requestFocus()
                } catch (_: Exception) {
                }
            } else if (!hasRestoredInitialFocus) {
                hasRestoredInitialFocus = true
                val targetId = lastFocusedMovieId
                val targetIndex = if (targetId != null) movies.indexOfFirst { it.movie.identifier == targetId } else -1
                try {
                    if (targetIndex >= 0) {
                        gridState.scrollToItem(targetIndex)
                        returningItemFocusRequester.requestFocus()
                    } else {
                        firstItemFocusRequester.requestFocus()
                    }
                } catch (_: Exception) {
                }
            }
        }
    }

    Scaffold(
        topBar = {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(Color.Black)
            ) {
                TopAppBar(
                    modifier = Modifier.focusProperties {
                        up = FocusRequester.Cancel
                        left = FocusRequester.Cancel
                    },
                    title = {
                        Column {
                            val titleSuffix = when {
                                isAdult -> if (adultSubFilter == "HARD") " • Hard (XXX)" else " • Soft"
                                isTimeMachine && timeMachineDecade != "ALL" -> {
                                    val label = decadeTabs.firstOrNull { it.first == timeMachineDecade }?.second ?: timeMachineDecade
                                    " • $label"
                                }
                                else -> ""
                            }
                            Text(
                                text = (selectedGenre?.title ?: "Žanr") + titleSuffix,
                                color = Color.White,
                                fontWeight = FontWeight.Bold,
                                fontSize = 17.sp
                            )
                            if (totalCount > 0) {
                                Text(
                                    text = "Stranica $currentPage od $totalPages • Ukupno $totalCount naslova",
                                    color = Color.Gray,
                                    fontSize = 11.sp
                                )
                            }
                        }
                    },
                    navigationIcon = {
                        TvHighlightIconButton(
                            onClick = onBackClick,
                            contentDescription = "Povratak",
                            modifier = Modifier
                                .focusRequester(backBtnFR)
                                .focusProperties {
                                    left = FocusRequester.Cancel
                                    if (isAdult) {
                                        down = if (adultSubFilter == "HARD") hardTabFR else softTabFR
                                    } else if (isTimeMachine) {
                                        val activeIdx = decadeTabs.indexOfFirst { it.first == timeMachineDecade }.coerceAtLeast(0)
                                        down = decadeFocusRequesters[activeIdx]
                                    }
                                }
                        ) {
                            Icon(
                                Icons.Default.ArrowBack,
                                contentDescription = "Povratak",
                                tint = Color.White,
                                modifier = Modifier.size(20.dp)
                            )
                        }
                    },
                    colors = TopAppBarDefaults.topAppBarColors(containerColor = Color.Black)
                )

                if (isAdult) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 14.dp, vertical = 4.dp)
                            .focusGroup(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp)
                    ) {
                        AdultSubTabButton(
                            title = "💋 18+ Soft (Erotski, trileri, komedije i dok.)",
                            isSelected = adultSubFilter == "SOFT",
                            modifier = Modifier
                                .weight(1f)
                                .focusRequester(softTabFR)
                                .focusProperties {
                                    up = backBtnFR
                                    left = FocusRequester.Cancel
                                    right = hardTabFR
                                    if (movies.isNotEmpty()) down = firstItemFocusRequester
                                },
                            onClick = { viewModel.setAdultSubFilter("SOFT") }
                        )
                        AdultSubTabButton(
                            title = "🔥 18+ Hard (Eksplicitni XXX)",
                            isSelected = adultSubFilter == "HARD",
                            modifier = Modifier
                                .weight(1f)
                                .focusRequester(hardTabFR)
                                .focusProperties {
                                    up = backBtnFR
                                    left = softTabFR
                                    right = FocusRequester.Cancel
                                    if (movies.isNotEmpty()) down = firstItemFocusRequester
                                },
                            onClick = { viewModel.setAdultSubFilter("HARD") }
                        )
                    }
                }

                if (isTimeMachine) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(horizontal = 14.dp, vertical = 4.dp)
                            .focusGroup(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp)
                    ) {
                        decadeTabs.forEachIndexed { idx, (key, label) ->
                            AdultSubTabButton(
                                title = label,
                                isSelected = timeMachineDecade == key,
                                modifier = Modifier
                                    .weight(1f)
                                    .focusRequester(decadeFocusRequesters[idx])
                                    .focusProperties {
                                        up = backBtnFR
                                        left = if (idx == 0) FocusRequester.Cancel else decadeFocusRequesters[idx - 1]
                                        right = if (idx == decadeTabs.lastIndex) FocusRequester.Cancel else decadeFocusRequesters[idx + 1]
                                        if (movies.isNotEmpty()) down = firstItemFocusRequester
                                    },
                                onClick = { viewModel.setTimeMachineDecade(key) }
                            )
                        }
                    }
                }
            }
        },
        bottomBar = {
            if (totalPages > 1) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(Color(0xFF121212))
                        .padding(horizontal = 14.dp, vertical = 7.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    PaginationNavButton(
                        text = "◀ Prethodna",
                        enabled = currentPage > 1 && !isLoading,
                        isPrimary = false,
                        modifier = Modifier.focusProperties { left = FocusRequester.Cancel },
                        onClick = {
                            val nextPage = currentPage - 1
                            targetPageForFirstFocus = nextPage
                            viewModel.savedGenreScrollIndex = 0
                            viewModel.savedGenreScrollOffset = 0
                            viewModel.clearLastFocusedMovie()
                            try {
                                Coil.imageLoader(context).memoryCache?.clear()
                            } catch (_: Exception) {
                            }
                            viewModel.loadGenrePage(nextPage)
                        }
                    )

                    Text(
                        text = "$currentPage / $totalPages",
                        color = Color.White,
                        fontWeight = FontWeight.Bold,
                        fontSize = 13.sp
                    )

                    PaginationNavButton(
                        text = "Sljedeća ▶",
                        enabled = currentPage < totalPages && !isLoading,
                        isPrimary = true,
                        modifier = Modifier.focusProperties { right = FocusRequester.Cancel },
                        onClick = {
                            val nextPage = currentPage + 1
                            targetPageForFirstFocus = nextPage
                            viewModel.savedGenreScrollIndex = 0
                            viewModel.savedGenreScrollOffset = 0
                            viewModel.clearLastFocusedMovie()
                            try {
                                Coil.imageLoader(context).memoryCache?.clear()
                            } catch (_: Exception) {
                            }
                            viewModel.loadGenrePage(nextPage)
                        }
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
                CircularProgressIndicator(color = Color.Red, modifier = Modifier.size(36.dp))
            }
        } else if (movies.isEmpty()) {
            Box(
                modifier = Modifier.fillMaxSize().padding(paddingValues),
                contentAlignment = Alignment.Center
            ) {
                Text("Nema pronađenih naslova na ovoj stranici.", color = Color.Gray, fontSize = 14.sp)
            }
        } else {
            LazyVerticalGrid(
                state = gridState,
                columns = GridCells.Adaptive(minSize = 100.dp),
                contentPadding = PaddingValues(start = 14.dp, top = 12.dp, end = 14.dp, bottom = 58.dp),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
                modifier = Modifier
                    .fillMaxSize()
                    .padding(paddingValues)
                    .throttleGenreVerticalDpad()
            ) {
                itemsIndexed(
                    items = movies,
                    key = { index, item -> "${item.movie.identifier}_$index" }
                ) { index, ratedMovie ->
                    val isAuthor = ratedMovie.movie.identifier.startsWith("AUTHOR|")
                    val isFranchise = ratedMovie.movie.identifier.startsWith("FRANCHISE|")
                    val isReturningItem = lastFocusedMovieId != null && ratedMovie.movie.identifier == lastFocusedMovieId
                    val itemModifier = when {
                        index == 0 && isReturningItem -> Modifier
                            .focusRequester(firstItemFocusRequester)
                            .focusRequester(returningItemFocusRequester)
                        index == 0 -> Modifier.focusRequester(firstItemFocusRequester)
                        isReturningItem -> Modifier.focusRequester(returningItemFocusRequester)
                        else -> Modifier
                    }
                    when {
                        isAuthor -> GenreAuthorGridCard(
                            authorName = ratedMovie.movie.title,
                            photoUrl = viewModel.staticAuthorImages[ratedMovie.movie.title],
                            modifier = itemModifier,
                            onClick = {
                                viewModel.savedGenreScrollIndex = gridState.firstVisibleItemIndex
                                viewModel.savedGenreScrollOffset = gridState.firstVisibleItemScrollOffset
                                viewModel.rememberSelectedItem(ratedMovie.movie)
                                onMovieClick(ratedMovie.movie)
                            }
                        )
                        isFranchise -> GenreFranchiseGridCard(
                            franchiseName = ratedMovie.movie.title,
                            photoUrl = viewModel.staticFranchiseImages[ratedMovie.movie.title],
                            modifier = itemModifier,
                            onClick = {
                                viewModel.savedGenreScrollIndex = gridState.firstVisibleItemIndex
                                viewModel.savedGenreScrollOffset = gridState.firstVisibleItemScrollOffset
                                viewModel.rememberSelectedItem(ratedMovie.movie)
                                onMovieClick(ratedMovie.movie)
                            }
                        )
                        else -> GenreMovieGridCard(
                            ratedMovie = ratedMovie,
                            isSeries = isSeries,
                            modifier = itemModifier,
                            onClick = {
                                viewModel.savedGenreScrollIndex = gridState.firstVisibleItemIndex
                                viewModel.savedGenreScrollOffset = gridState.firstVisibleItemScrollOffset
                                viewModel.rememberSelectedItem(ratedMovie.movie)
                                onMovieClick(ratedMovie.movie)
                            }
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun AdultSubTabButton(
    title: String,
    isSelected: Boolean,
    modifier: Modifier = Modifier,
    onClick: () -> Unit
) {
    val interactionSource = remember { MutableInteractionSource() }
    val isFocused by interactionSource.collectIsFocusedAsState()

    val bgColor = when {
        isFocused -> Color(0xFFE50914)
        isSelected -> Color(0xFF2B1215)
        else -> Color(0xFF1A1A1A)
    }
    val borderColor = when {
        isFocused -> Color.White
        isSelected -> Color(0xFFE50914)
        else -> Color(0xFF333333)
    }

    Box(
        modifier = modifier
            .height(34.dp)
            .clip(RoundedCornerShape(8.dp))
            .background(bgColor)
            .border(if (isFocused || isSelected) 1.5.dp else 1.dp, borderColor, RoundedCornerShape(8.dp))
            .clickable(interactionSource = interactionSource, indication = null) { onClick() }
            .focusable(interactionSource = interactionSource)
            .padding(horizontal = 10.dp),
        contentAlignment = Alignment.Center
    ) {
        Text(
            text = title,
            color = Color.White,
            fontSize = 11.sp,
            fontWeight = if (isFocused || isSelected) FontWeight.Bold else FontWeight.Medium,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis
        )
    }
}

@Composable
private fun PaginationNavButton(
    text: String,
    enabled: Boolean,
    isPrimary: Boolean,
    modifier: Modifier = Modifier,
    onClick: () -> Unit
) {
    val interactionSource = remember { MutableInteractionSource() }
    val isFocused by interactionSource.collectIsFocusedAsState()

    val bgColor = when {
        !enabled -> Color(0xFF1A1A1A)
        isFocused -> Color(0xFFFFD54F)
        isPrimary -> Color(0xFFE50914)
        else -> Color(0xFF282828)
    }
    val contentColor = when {
        !enabled -> Color.DarkGray
        isFocused -> Color.Black
        else -> Color.White
    }

    Box(
        modifier = modifier
            .scale(if (isFocused && enabled) 1.07f else 1.0f)
            .clip(RoundedCornerShape(6.dp))
            .background(bgColor)
            .then(
                if (isFocused && enabled) Modifier.border(2.dp, Color.White, RoundedCornerShape(6.dp))
                else Modifier
            )
            .clickable(
                enabled = enabled,
                interactionSource = interactionSource,
                indication = null,
                onClick = onClick
            )
            .focusable(enabled = enabled, interactionSource = interactionSource)
            .padding(horizontal = 14.dp, vertical = 7.dp),
        contentAlignment = Alignment.Center
    ) {
        Text(
            text = text,
            color = contentColor,
            fontSize = 12.sp,
            fontWeight = FontWeight.Bold
        )
    }
}

@Composable
private fun GenreAuthorGridCard(
    authorName: String,
    photoUrl: String?,
    modifier: Modifier = Modifier,
    onClick: () -> Unit
) {
    var isFocused by remember { mutableStateOf(false) }

    Column(
        modifier = modifier
            .fillMaxWidth()
            .scale(if (isFocused) 1.04f else 1.0f)
            .onFocusChanged { isFocused = it.isFocused }
            .clickable { onClick() }
            .focusable(),
        horizontalAlignment = Alignment.CenterHorizontally
    ) {
        Card(
            modifier = Modifier
                .fillMaxWidth()
                .aspectRatio(0.70f)
                .then(
                    if (isFocused) Modifier.border(2.dp, Color(0xFFFFD54F), RoundedCornerShape(10.dp))
                    else Modifier
                ),
            shape = RoundedCornerShape(10.dp),
            colors = CardDefaults.cardColors(containerColor = Color(0xFF1A1A1A)),
            elevation = CardDefaults.cardElevation(defaultElevation = if (isFocused) 8.dp else 3.dp)
        ) {
            Box(
                modifier = Modifier.fillMaxSize(),
                contentAlignment = Alignment.Center
            ) {
                if (!photoUrl.isNullOrBlank()) {
                    SubcomposeAsyncImage(
                        model = ImageRequest.Builder(LocalContext.current)
                            .data(photoUrl)
                            .size(300, 420)
                            .scale(Scale.FILL)
                            .crossfade(false)
                            .build(),
                        contentDescription = authorName,
                        contentScale = ContentScale.Crop,
                        modifier = Modifier.fillMaxSize(),
                        error = {
                            AuthorFallbackInitials(authorName)
                        }
                    )
                } else {
                    AuthorFallbackInitials(authorName)
                }

                Box(
                    modifier = Modifier
                        .align(Alignment.BottomCenter)
                        .fillMaxWidth()
                        .height(34.dp)
                        .background(
                            Brush.verticalGradient(
                                colors = listOf(Color.Transparent, Color.Black.copy(alpha = 0.85f))
                            )
                        )
                )
            }
        }

        Spacer(modifier = Modifier.height(5.dp))

        Text(
            text = authorName,
            color = if (isFocused) Color(0xFFFFD54F) else Color.White,
            fontSize = 11.sp,
            fontWeight = if (isFocused) FontWeight.Bold else FontWeight.SemiBold,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            textAlign = TextAlign.Center,
            lineHeight = 14.sp,
            modifier = Modifier.fillMaxWidth()
        )
    }
}

@Composable
private fun GenreFranchiseGridCard(
    franchiseName: String,
    photoUrl: String?,
    modifier: Modifier = Modifier,
    onClick: () -> Unit
) {
    var isFocused by remember { mutableStateOf(false) }

    Column(
        modifier = modifier
            .fillMaxWidth()
            .scale(if (isFocused) 1.04f else 1.0f)
            .onFocusChanged { isFocused = it.isFocused }
            .clickable { onClick() }
            .focusable(),
        horizontalAlignment = Alignment.CenterHorizontally
    ) {
        Card(
            modifier = Modifier
                .fillMaxWidth()
                .aspectRatio(0.70f)
                .then(
                    if (isFocused) Modifier.border(2.dp, Color(0xFFFFD54F), RoundedCornerShape(10.dp))
                    else Modifier
                ),
            shape = RoundedCornerShape(10.dp),
            colors = CardDefaults.cardColors(containerColor = Color(0xFF1A1A1A)),
            elevation = CardDefaults.cardElevation(defaultElevation = if (isFocused) 8.dp else 3.dp)
        ) {
            Box(
                modifier = Modifier.fillMaxSize(),
                contentAlignment = Alignment.Center
            ) {
                if (!photoUrl.isNullOrBlank()) {
                    SubcomposeAsyncImage(
                        model = ImageRequest.Builder(LocalContext.current)
                            .data(photoUrl)
                            .size(300, 420)
                            .scale(Scale.FILL)
                            .crossfade(false)
                            .build(),
                        contentDescription = franchiseName,
                        contentScale = ContentScale.Crop,
                        modifier = Modifier.fillMaxSize(),
                        error = {
                            AuthorFallbackInitials(franchiseName)
                        }
                    )
                } else {
                    AuthorFallbackInitials(franchiseName)
                }

                Box(
                    modifier = Modifier
                        .align(Alignment.BottomCenter)
                        .fillMaxWidth()
                        .height(34.dp)
                        .background(
                            Brush.verticalGradient(
                                colors = listOf(Color.Transparent, Color.Black.copy(alpha = 0.85f))
                            )
                        )
                )
            }
        }

        Spacer(modifier = Modifier.height(5.dp))

        Text(
            text = franchiseName,
            color = if (isFocused) Color(0xFFFFD54F) else Color.White,
            fontSize = 11.sp,
            fontWeight = if (isFocused) FontWeight.Bold else FontWeight.SemiBold,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            textAlign = TextAlign.Center,
            lineHeight = 14.sp,
            modifier = Modifier.fillMaxWidth()
        )
    }
}

@Composable
private fun AuthorFallbackInitials(authorName: String) {
    val initials = authorName
        .split(" ")
        .filter { it.isNotBlank() }
        .take(2)
        .joinToString("") { it.first().uppercaseChar().toString() }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(
                Brush.linearGradient(
                    colors = listOf(Color(0xFF2B2B2B), Color(0xFF141414))
                )
            ),
        contentAlignment = Alignment.Center
    ) {
        Text(
            text = initials,
            color = Color(0xFFE50914),
            fontSize = 22.sp,
            fontWeight = FontWeight.ExtraBold
        )
    }
}

@Composable
private fun GenreMovieGridCard(
    ratedMovie: RatedMovie,
    isSeries: Boolean = false,
    modifier: Modifier = Modifier,
    onClick: () -> Unit
) {
    var isFocused by remember { mutableStateOf(false) }
    val context = LocalContext.current

    val sbItem = remember(ratedMovie.movie.identifier) {
        SupabaseRepository.findByArchiveId(ratedMovie.movie.identifier)
    }

    var resolvedTitle by remember(ratedMovie.movie.identifier) {
        mutableStateOf(
            sbItem?.title?.takeIf { it.isNotBlank() }
                ?: ArchiveMetadataService.getCachedCroatianTitle(ratedMovie.movie.identifier)
                ?: ratedMovie.movie.title
        )
    }

    val initialPoster = remember(ratedMovie.movie.identifier, sbItem) {
        sbItem?.posterUrl?.takeIf { it.isNotBlank() }
            ?: ArchiveMetadataService.getCachedPosterUrl(ratedMovie.movie.identifier)
            ?: "https://archive.org/services/img/${ratedMovie.movie.identifier}"
    }
    var posterUrl by remember(ratedMovie.movie.identifier) {
        mutableStateOf(initialPoster)
    }

    LaunchedEffect(ratedMovie.movie.identifier) {
        if (sbItem == null) {
            val info = ArchiveMetadataService.fetchFastCardInfo(
                identifier = ratedMovie.movie.identifier,
                rawTitle = ratedMovie.movie.title,
                isSeries = isSeries
            )
            if (info.croatianTitle.isNotBlank()) {
                resolvedTitle = info.croatianTitle
            }
            if (!info.posterUrl.isNullOrBlank()) {
                posterUrl = info.posterUrl
            }
        }
    }

    Column(
        modifier = modifier
            .fillMaxWidth()
            .scale(if (isFocused) 1.04f else 1.0f)
            .onFocusChanged { isFocused = it.isFocused }
            .clickable { onClick() }
            .focusable(),
        horizontalAlignment = Alignment.CenterHorizontally
    ) {
        Card(
            modifier = Modifier
                .fillMaxWidth()
                .aspectRatio(0.68f)
                .then(
                    if (isFocused) Modifier.border(2.dp, Color(0xFFFFD54F), RoundedCornerShape(8.dp))
                    else Modifier
                ),
            shape = RoundedCornerShape(8.dp),
            colors = CardDefaults.cardColors(containerColor = Color(0xFF1A1A1A)),
            elevation = CardDefaults.cardElevation(defaultElevation = if (isFocused) 8.dp else 3.dp)
        ) {
            Box(modifier = Modifier.fillMaxSize()) {
                SubcomposeAsyncImage(
                    model = ImageRequest.Builder(context)
                        .data(posterUrl)
                        .size(280, 400)
                        .scale(Scale.FILL)
                        .crossfade(false)
                        .build(),
                    contentDescription = resolvedTitle,
                    contentScale = ContentScale.Crop,
                    modifier = Modifier.fillMaxSize(),
                    error = {
                        Box(
                            modifier = Modifier
                                .fillMaxSize()
                                .background(Color(0xFF222222))
                                .padding(6.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Text(
                                text = resolvedTitle,
                                color = Color.LightGray,
                                fontSize = 10.sp,
                                textAlign = TextAlign.Center,
                                maxLines = 4,
                                overflow = TextOverflow.Ellipsis
                            )
                        }
                    }
                )

                if (ratedMovie.rating.isNotEmpty()) {
                    Surface(
                        modifier = Modifier
                            .align(Alignment.TopEnd)
                            .padding(5.dp),
                        shape = RoundedCornerShape(4.dp),
                        color = Color.Black.copy(alpha = 0.85f),
                        border = BorderStroke(1.dp, Color(0xFFFFC107).copy(alpha = 0.7f))
                    ) {
                        Text(
                            text = "★ ${ratedMovie.rating}",
                            color = Color(0xFFFFC107),
                            fontSize = 9.sp,
                            fontWeight = FontWeight.Bold,
                            modifier = Modifier.padding(horizontal = 4.dp, vertical = 2.dp)
                        )
                    }
                }
            }
        }

        Spacer(modifier = Modifier.height(5.dp))

        Text(
            text = resolvedTitle,
            color = if (isFocused) Color(0xFFFFD54F) else Color.White,
            fontSize = 11.sp,
            fontWeight = if (isFocused) FontWeight.Bold else FontWeight.Medium,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
            textAlign = TextAlign.Center,
            lineHeight = 14.sp,
            modifier = Modifier.fillMaxWidth()
        )
    }
}
