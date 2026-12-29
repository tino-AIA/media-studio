package com.example.mediastudio.data.profile

import android.content.Context
import androidx.compose.ui.graphics.Color
import org.json.JSONArray
import org.json.JSONObject

data class AvatarOption(
    val id: String,
    val colorHex: Long,
    val label: String,
    val emoji: String
)

data class UserProfile(
    val id: String,
    val name: String,
    val avatarColorHex: Long,
    val avatarEmoji: String,
    val avatarId: String = "avatar_01_knight"
)

object ProfileStore {
    private const val PREFS_NAME = "mediastudio_profiles"
    private const val KEY_PROFILES_JSON = "profiles_json"
    private const val KEY_ACTIVE_PROFILE_ID = "active_profile_id"
    private const val MAX_PROFILES = 4

    val AVAILABLE_AVATAR_OPTIONS: List<AvatarOption> = listOf(
        AvatarOption("avatar_01_knight", 0xFF1E3A8AL, "Mračni vitez", "🦇"),
        AvatarOption("avatar_02_cyborg", 0xFF991B1BL, "Kiborg T-800", "🤖"),
        AvatarOption("avatar_03_gaul", 0xFF166534L, "Galski ratnik", "⚔️"),
        AvatarOption("avatar_04_detective", 0xFFB45309L, "Detektiv Clouseau", "🕵️"),
        AvatarOption("avatar_05_blue_warrior", 0xFF0E7490L, "Plavi ratnik", "🌊"),
        AvatarOption("avatar_06_astronaut", 0xFF5B21B6L, "Svemirski heroj", "🚀"),
        AvatarOption("avatar_07_super_warrior", 0xFFDC2626L, "Super ratnica", "🛡️"),
        AvatarOption("avatar_08_cyberpunk", 0xFF2563EBL, "Cyberpunk rebelka", "🎧"),
        AvatarOption("avatar_09_adventurer", 0xFFC2410CL, "Pustolovka", "🧭"),
        AvatarOption("avatar_10_noir_spy", 0xFF6B21A8L, "Noir špijunka", "🕶️"),
        AvatarOption("avatar_11_elf_princess", 0xFF0D9488L, "Vilinska princeza", "✨"),
        AvatarOption("avatar_12_retro_pilot", 0xFFCA8A04L, "Retro pilotkinja", "✈️"),
        AvatarOption("avatar_13_pirate_captain", 0xFFB45309L, "Gusarski kapetan", "🏴‍☠️"),
        AvatarOption("avatar_14_wizard", 0xFF7E22CEL, "Čarobnjak", "🧙"),
        AvatarOption("avatar_15_samurai", 0xFFB91C1CL, "Samuraj", "🗡️"),
        AvatarOption("avatar_16_cowboy", 0xFFC2410CL, "Divlji zapad", "🤠"),
        AvatarOption("avatar_17_secret_agent", 0xFF0284C7L, "Tajni agent", "🕵️‍♂️"),
        AvatarOption("avatar_18_space_marine", 0xFF15803DL, "Svemirski ratnik", "🪖"),
        AvatarOption("avatar_19_ice_queen", 0xFF0369A1L, "Ledena kraljica", "❄️"),
        AvatarOption("avatar_20_female_samurai", 0xFFBE123CL, "Samurajka", "⚔️"),
        AvatarOption("avatar_21_cyber_woman", 0xFF7C3AEDL, "Kibernetkinja", "🔮"),
        AvatarOption("avatar_22_sorceress", 0xFF15803DL, "Čarobnica", "🪄"),
        AvatarOption("avatar_23_female_pirate", 0xFFCA8A04L, "Gusarica", "🦜"),
        AvatarOption("avatar_24_female_agent", 0xFF0F766EL, "Tajna agentica", "💼")
    )

    val AVAILABLE_AVATARS: List<Pair<Long, String>> = AVAILABLE_AVATAR_OPTIONS.map { it.colorHex to it.emoji }

    private fun defaultProfiles(): List<UserProfile> = listOf(
        UserProfile("p1", "Profil 1", 0xFF1E3A8AL, "🦇", "avatar_01_knight"),
        UserProfile("p2", "Profil 2", 0xFFDC2626L, "🛡️", "avatar_07_super_warrior"),
        UserProfile("p3", "Profil 3", 0xFF15803DL, "🪖", "avatar_18_space_marine"),
        UserProfile("p4", "Gosti", 0xFF7E22CEL, "🧙", "avatar_14_wizard")
    )

    fun loadProfiles(context: Context): List<UserProfile> {
        return try {
            val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            val raw = prefs.getString(KEY_PROFILES_JSON, null)
            if (raw.isNullOrBlank()) {
                val defs = defaultProfiles()
                saveProfiles(context, defs)
                defs
            } else {
                val arr = JSONArray(raw)
                val list = mutableListOf<UserProfile>()
                for (i in 0 until arr.length()) {
                    val o = arr.optJSONObject(i) ?: continue
                    val fallbackOpt = AVAILABLE_AVATAR_OPTIONS[i % AVAILABLE_AVATAR_OPTIONS.size]
                    val id = o.optString("id").ifBlank { "p${i + 1}" }
                    val name = o.optString("name").ifBlank { "Profil ${i + 1}" }
                    val colorHex = o.optLong("color", fallbackOpt.colorHex)
                    val emoji = o.optString("emoji").ifBlank { fallbackOpt.emoji }
                    val avatarId = o.optString("avatarId").ifBlank { fallbackOpt.id }
                    list.add(UserProfile(id, name, colorHex, emoji, avatarId))
                }
                if (list.isEmpty()) defaultProfiles() else list.take(MAX_PROFILES)
            }
        } catch (_: Exception) {
            defaultProfiles()
        }
    }

    fun saveProfiles(context: Context, profiles: List<UserProfile>) {
        try {
            val arr = JSONArray()
            profiles.take(MAX_PROFILES).forEach { p ->
                arr.put(
                    JSONObject().apply {
                        put("id", p.id)
                        put("name", p.name.trim().ifBlank { "Profil" }.take(18))
                        put("color", p.avatarColorHex)
                        put("emoji", p.avatarEmoji)
                        put("avatarId", p.avatarId)
                    }
                )
            }
            context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                .edit()
                .putString(KEY_PROFILES_JSON, arr.toString())
                .apply()
        } catch (_: Exception) {
        }
    }

    fun getActiveProfileId(context: Context): String {
        return try {
            val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            val saved = prefs.getString(KEY_ACTIVE_PROFILE_ID, null)
            if (!saved.isNullOrBlank()) saved else "p1"
        } catch (_: Exception) {
            "p1"
        }
    }

    fun getActiveProfile(context: Context): UserProfile {
        val profiles = loadProfiles(context)
        val activeId = getActiveProfileId(context)
        return profiles.firstOrNull { it.id == activeId } ?: profiles.first()
    }

    fun setActiveProfileId(context: Context, profileId: String) {
        try {
            context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                .edit()
                .putString(KEY_ACTIVE_PROFILE_ID, profileId)
                .apply()
        } catch (_: Exception) {
        }
    }

    fun updateProfile(
        context: Context,
        profileId: String,
        newName: String,
        newColorHex: Long,
        newEmoji: String,
        newAvatarId: String = ""
    ): List<UserProfile> {
        val updated = loadProfiles(context).map { p ->
            if (p.id == profileId) {
                p.copy(
                    name = newName.trim().ifBlank { p.name }.take(18),
                    avatarColorHex = newColorHex,
                    avatarEmoji = newEmoji,
                    avatarId = newAvatarId.ifBlank { p.avatarId }
                )
            } else {
                p
            }
        }
        saveProfiles(context, updated)
        return updated
    }

    fun colorFromHex(hex: Long): Color = Color(hex)
}
