package com.example.mediastudio.ui.screens

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.focus.FocusDirection
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.example.mediastudio.data.profile.ProfileStore
import com.example.mediastudio.data.profile.UserProfile

@Composable
private fun AvatarArtwork(
    avatarId: String,
    fallbackColorHex: Long,
    fallbackEmoji: String,
    emojiSizeSp: Int = 44,
    modifier: Modifier = Modifier
) {
    val context = LocalContext.current
    val resId = remember(avatarId) {
        if (avatarId.isBlank()) 0
        else context.resources.getIdentifier(avatarId, "drawable", context.packageName)
    }
    Box(
        modifier = modifier.background(ProfileStore.colorFromHex(fallbackColorHex)),
        contentAlignment = Alignment.Center
    ) {
        if (resId != 0) {
            Image(
                painter = painterResource(id = resId),
                contentDescription = avatarId,
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize()
            )
        } else {
            Text(
                text = fallbackEmoji,
                fontSize = emojiSizeSp.sp
            )
        }
    }
}

@Composable
fun ProfileSelectionScreen(
    onProfileSelected: (UserProfile) -> Unit
) {
    val context = LocalContext.current
    var profiles by remember { mutableStateOf(ProfileStore.loadProfiles(context)) }
    var isEditMode by remember { mutableStateOf(false) }
    var editingProfile by remember { mutableStateOf<UserProfile?>(null) }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(Color(0xFF0A0B0F)),
        contentAlignment = Alignment.Center
    ) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(28.dp),
            modifier = Modifier.padding(horizontal = 32.dp)
        ) {
            Text(
                text = if (isEditMode) "Uredi profile" else "Tko gleda?",
                color = Color.White,
                fontSize = 32.sp,
                fontWeight = FontWeight.Bold
            )

            Row(
                horizontalArrangement = Arrangement.spacedBy(24.dp),
                verticalAlignment = Alignment.Top
            ) {
                profiles.forEach { profile ->
                    val interaction = remember { MutableInteractionSource() }
                    val isFocused by interaction.collectIsFocusedAsState()

                    Column(
                        horizontalAlignment = Alignment.CenterHorizontally,
                        modifier = Modifier
                            .width(126.dp)
                            .clickable(interactionSource = interaction, indication = null) {
                                if (isEditMode) {
                                    editingProfile = profile
                                } else {
                                    ProfileStore.setActiveProfileId(context, profile.id)
                                    onProfileSelected(profile)
                                }
                            }
                    ) {
                        Box(
                            modifier = Modifier
                                .size(112.dp)
                                .clip(RoundedCornerShape(16.dp))
                                .border(
                                    width = if (isFocused) 4.dp else 1.5.dp,
                                    color = if (isFocused) Color.White else Color.White.copy(alpha = 0.25f),
                                    shape = RoundedCornerShape(16.dp)
                                ),
                            contentAlignment = Alignment.Center
                        ) {
                            AvatarArtwork(
                                avatarId = profile.avatarId,
                                fallbackColorHex = profile.avatarColorHex,
                                fallbackEmoji = profile.avatarEmoji,
                                emojiSizeSp = 48,
                                modifier = Modifier.fillMaxSize()
                            )
                            if (isEditMode) {
                                Box(
                                    modifier = Modifier
                                        .fillMaxSize()
                                        .background(Color.Black.copy(alpha = 0.50f)),
                                    contentAlignment = Alignment.Center
                                ) {
                                    Text(
                                        text = "✎",
                                        color = Color.White,
                                        fontSize = 34.sp,
                                        fontWeight = FontWeight.Bold
                                    )
                                }
                            }
                        }

                        Spacer(modifier = Modifier.height(10.dp))

                        Text(
                            text = profile.name,
                            color = if (isFocused) Color.White else Color(0xFFB8BDC7),
                            fontSize = 15.sp,
                            fontWeight = if (isFocused) FontWeight.Bold else FontWeight.Medium,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            textAlign = TextAlign.Center
                        )
                    }
                }
            }

            val editBtnInteraction = remember { MutableInteractionSource() }
            val isEditBtnFocused by editBtnInteraction.collectIsFocusedAsState()
            Box(
                modifier = Modifier
                    .background(
                        color = if (isEditBtnFocused) Color.White else Color(0xFF1F232E),
                        shape = RoundedCornerShape(10.dp)
                    )
                    .border(
                        width = if (isEditBtnFocused) 2.5.dp else 1.dp,
                        color = if (isEditBtnFocused) Color.White else Color.White.copy(alpha = 0.35f),
                        shape = RoundedCornerShape(10.dp)
                    )
                    .clickable(interactionSource = editBtnInteraction, indication = null) {
                        isEditMode = !isEditMode
                    }
                    .padding(horizontal = 24.dp, vertical = 10.dp)
            ) {
                Text(
                    text = if (isEditMode) "Gotovo" else "Uredi profile",
                    color = if (isEditBtnFocused) Color.Black else Color.White,
                    fontSize = 14.sp,
                    fontWeight = FontWeight.Bold
                )
            }
        }
    }

    editingProfile?.let { target ->
        var draftName by remember(target.id) { mutableStateOf(target.name) }
        var draftColor by remember(target.id) { mutableLongStateOf(target.avatarColorHex) }
        var draftEmoji by remember(target.id) { mutableStateOf(target.avatarEmoji) }
        var draftAvatarId by remember(target.id) { mutableStateOf(target.avatarId) }
        val focusManager = LocalFocusManager.current
        val keyboardController = LocalSoftwareKeyboardController.current
        val firstAvatarFocus = remember { FocusRequester() }

        AlertDialog(
            onDismissRequest = { editingProfile = null },
            containerColor = Color(0xFF161922),
            title = {
                Text(
                    text = "Uredi profil",
                    color = Color.White,
                    fontWeight = FontWeight.Bold
                )
            },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    OutlinedTextField(
                        value = draftName,
                        onValueChange = { if (it.length <= 18) draftName = it },
                        label = { Text("Naziv profila", color = Color.LightGray) },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                        keyboardActions = KeyboardActions(
                            onDone = {
                                keyboardController?.hide()
                                try {
                                    firstAvatarFocus.requestFocus()
                                } catch (_: Exception) {
                                    focusManager.moveFocus(FocusDirection.Down)
                                }
                            },
                            onNext = {
                                keyboardController?.hide()
                                try {
                                    firstAvatarFocus.requestFocus()
                                } catch (_: Exception) {
                                    focusManager.moveFocus(FocusDirection.Down)
                                }
                            }
                        ),
                        colors = OutlinedTextFieldDefaults.colors(
                            focusedTextColor = Color.White,
                            unfocusedTextColor = Color.White,
                            focusedBorderColor = Color.White,
                            unfocusedBorderColor = Color.Gray
                        ),
                        modifier = Modifier
                            .fillMaxWidth()
                            .onPreviewKeyEvent { ev ->
                                if (ev.type == KeyEventType.KeyDown && ev.key == Key.DirectionDown) {
                                    keyboardController?.hide()
                                    try {
                                        firstAvatarFocus.requestFocus()
                                    } catch (_: Exception) {
                                        focusManager.moveFocus(FocusDirection.Down)
                                    }
                                    true
                                } else {
                                    false
                                }
                            }
                    )

                    Text(
                        text = "Odaberi avatar (24 filmska lika)",
                        color = Color(0xFFD0D4DC),
                        fontSize = 13.sp,
                        fontWeight = FontWeight.SemiBold
                    )

                    LazyVerticalGrid(
                        columns = GridCells.Fixed(6),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                        modifier = Modifier.height(220.dp)
                    ) {
                        items(ProfileStore.AVAILABLE_AVATAR_OPTIONS) { opt ->
                            val isFirst = opt.id == ProfileStore.AVAILABLE_AVATAR_OPTIONS.firstOrNull()?.id
                            val selected = draftAvatarId == opt.id
                            val cellInteraction = remember { MutableInteractionSource() }
                            val isCellFocused by cellInteraction.collectIsFocusedAsState()
                            Column(
                                horizontalAlignment = Alignment.CenterHorizontally,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .then(if (isFirst) Modifier.focusRequester(firstAvatarFocus) else Modifier)
                                    .clickable(interactionSource = cellInteraction, indication = null) {
                                        draftColor = opt.colorHex
                                        draftEmoji = opt.emoji
                                        draftAvatarId = opt.id
                                    }
                            ) {
                                Box(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .aspectRatio(1f)
                                        .clip(RoundedCornerShape(10.dp))
                                        .border(
                                            width = if (selected || isCellFocused) 3.dp else 1.dp,
                                            color = if (selected || isCellFocused) Color.White else Color.White.copy(alpha = 0.25f),
                                            shape = RoundedCornerShape(10.dp)
                                        ),
                                    contentAlignment = Alignment.Center
                                ) {
                                    AvatarArtwork(
                                        avatarId = opt.id,
                                        fallbackColorHex = opt.colorHex,
                                        fallbackEmoji = opt.emoji,
                                        emojiSizeSp = 20,
                                        modifier = Modifier.fillMaxSize()
                                    )
                                }
                            }
                        }
                    }
                }
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        profiles = ProfileStore.updateProfile(
                            context = context,
                            profileId = target.id,
                            newName = draftName,
                            newColorHex = draftColor,
                            newEmoji = draftEmoji,
                            newAvatarId = draftAvatarId
                        )
                        editingProfile = null
                    }
                ) {
                    Text("Spremi", color = Color(0xFFE50914), fontWeight = FontWeight.Bold)
                }
            },
            dismissButton = {
                TextButton(onClick = { editingProfile = null }) {
                    Text("Odustani", color = Color.LightGray)
                }
            }
        )
    }
}
