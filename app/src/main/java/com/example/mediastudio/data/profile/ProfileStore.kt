package com.example.mediastudio.data.profile

import android.content.Context
import androidx.compose.ui.graphics.Color
import org.json.JSONArray
import org.json.JSONObject

data class UserProfile(
    val id: String,
    val name: String,
    val avatarColorHex: Long,
    val avatarEmoji: String
)

object ProfileStore {
    private const val PREFS_NAME = "mediastudio_profiles"
    private const val KEY_PROFILES_JSON = "profiles_json"
    private const val KEY_ACTIVE_PROFILE_ID = "active_profile_id"
    private const val MAX_PROFILES = 4

    val AVAILABLE_AVATARS: List<Pair<Long, String>> = listOf(
        0xFFE50914L to "🎬",
        0xFF2563EBL to "🍿",
        0xFF16A34AL to "🌟",
        0xFF9333EAL to "🎭",
        0xFFEA580CL to "🔥",
        0xFF0891B2L to "🚀",
        0xFFDB2777L to "🎵",
        0xFF4F46E5L to "👑",
        0xFF0D9488L to "🦊",
        0xFFCA8A04L to "⚡",
        0xFF64748BL to "🎧",
        0xFFDC2626L to "❤️"
    )

    private fun defaultProfiles(): List<UserProfile> = listOf(
        UserProfile("p1", "Profil 1", 0xFFE50914L, "🎬"),
        UserProfile("p2", "Profil 2", 0xFF2563EBL, "🍿"),
        UserProfile("p3", "Profil 3", 0xFF16A34AL, "🌟"),
        UserProfile("p4", "Gosti", 0xFF9333EAL, "🎭")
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
                    val id = o.optString("id").ifBlank { "p${i + 1}" }
                    val name = o.optString("name").ifBlank { "Profil ${i + 1}" }
                    val colorHex = o.optLong("color", AVAILABLE_AVATARS[i % AVAILABLE_AVATARS.size].first)
                    val emoji = o.optString("emoji").ifBlank { AVAILABLE_AVATARS[i % AVAILABLE_AVATARS.size].second }
                    list.add(UserProfile(id, name, colorHex, emoji))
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
        newEmoji: String
    ): List<UserProfile> {
        val updated = loadProfiles(context).map { p ->
            if (p.id == profileId) {
                p.copy(
                    name = newName.trim().ifBlank { p.name }.take(18),
                    avatarColorHex = newColorHex,
                    avatarEmoji = newEmoji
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
