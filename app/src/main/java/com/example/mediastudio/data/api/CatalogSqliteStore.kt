package com.example.mediastudio.data.api

import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.database.sqlite.SQLiteStatement
import java.util.Locale

class CatalogSqliteStore(context: Context) :
    SQLiteOpenHelper(context.applicationContext, DB_NAME, null, DB_VERSION) {

    companion object {
        private const val DB_NAME = "mediastudio_netflix_catalog_v1.db"
        private const val DB_VERSION = 1

        private val NON_LATIN_REGEX = Regex("[\u0400-\u04FF\u0370-\u03FF\u0600-\u06FF\u0900-\u0D7F\u3040-\u30FF\u4E00-\u9FFF\uAC00-\uD7AF]")
        private val YEAR_PAREN_REGEX = Regex("\\(\\d{4}\\)")
        private val NON_ALNUM_REGEX = Regex("[^a-z0-9čćžšđ]")
        private val ADULT_KEYWORDS = listOf(
            "18+", "erotski", "erotic", "erotica", "erotik", "xxx", "porn", "porno",
            "pornography", "adult film", "adult movie", "adultvhs", "softcore", "hardcore",
            "playboy", "penthouse", "orgy", "fetish", "nc-17", "alpha france", "nsfw",
            "vintage porn", "tinto brass", "jess franco", "zalman king", "just jaeckin",
            "radley metzger", "emmanuelle", "caligula", "kaligula", "showgirls",
            "basic instinct", "sirove strasti", "fifty shades", "365 days", "salò",
            "belle de jour", "shortbus", "nymphomaniac", "nimfomanka"
        )
        private val BLOCKED_MALE_GAY_REGEX = Regex(
            "(?i)(?:\\b(?:gay|gays|gej|gejevi|gejeva|homoseksual\\w*|homosexual\\w*|queer|lgbt\\w*|all[\\s._-]*male|" +
                "male[\\s._-]*gay|men[\\s._-]*on[\\s._-]*men|man[\\s._-]*on[\\s._-]*man|boy[\\s._-]*love|yaoi|bara|" +
                "twinks?|bareback\\w*|bel[\\s._-]*ami|corbin[\\s._-]*fisher|sean[\\s._-]*cody|cockyboys|" +
                "falcon[\\s._-]*studios|titan[\\s._-]*men|raging[\\s._-]*stallion|kristen[\\s._-]*bjorn|cazzo[\\s._-]*film)\\b)"
        )
        private val ANIM_GENRES = setOf(
            "animirani klasici", "disney i pixar klasici", "disney kratki crtići",
            "animirani filmovi", "klasični crtići", "animirane serije", "ex-yu crtići"
        )
        private val EX_YU_GENRES = setOf(
            "ex-yu filmovi", "ex-yu klasici", "ex-yu crtići", "ex-yu animirani", "ex-yu serije"
        )
        private val ALLOWED_LANGS = setOf(
            "en", "hr", "sr", "bs", "sl", "mk", "sh",
            "fr", "de", "it", "es", "pt", "nl", "sv", "da", "no", "fi",
            "pl", "cs", "sk", "hu", "is", "lv", "lt", "et", "la", "xx", "und"
        )
        private val ALLOWED_COUNTRIES = setOf(
            "US", "GB", "UK", "CA", "AU", "NZ", "IE",
            "HR", "RS", "BA", "SI", "MK", "ME", "YU",
            "FR", "DE", "IT", "ES", "PT", "NL", "BE", "SE", "DK", "NO", "FI", "AT", "CH",
            "PL", "CZ", "SK", "XC", "HU", "IS", "LV", "LT", "EE"
        )
        private val BANNED_LANGS = setOf(
            "ko", "zh", "cn", "hi", "ta", "te", "ml", "kn", "bn", "mr", "pa", "ur",
            "ms", "id", "tl", "th", "vi", "ar", "fa", "tr", "el", "ru", "uk", "ro"
        )
        private val BANNED_COUNTRIES = setOf(
            "KR", "CN", "TW", "HK", "JP", "IN", "MY", "ID", "PH", "TH", "VN",
            "SA", "AE", "EG", "TR", "GR", "RU", "UA", "RO"
        )
        private val SHORT_CARTOON_NOISE_REGEX = Regex(
            "(?i)(?:friday\\s+night\\s+funkin|zagrajmy|let'?s\\s*play|playthrough|walkthrough|longplay|" +
                "speedrun|retromat|funny\\s+cartoon\\s+for\\s+kids|cartoon\\s+love\\s+story|" +
                "sings\\s+goofy\\s+goober|animation\\s+breakdowns?|secret\\s+galaxy|the\\s+history\\s+of\\s+chip|" +
                "discovery\\s+education|cut\\s+sequence\\s+from|music\\s+and\\s+effects|minecraft|roblox|gacha\\s+life)"
        )
        private val CHRISTMAS_REGEX = Regex(
            "(?i)(?:\\b(?:božić|bozic|božićn[aieou]?|bozicn[aieou]?|christmas|xmas|santa\\s+claus|santa\\s+clause|djed\\s+mraz|grinch|sam\\s+u\\s+kući|home\\s+alone|polar\\s+express|christmas\\s+carol|it'?s\\s+a\\s+wonderful\\s+life|scrooge|the\\s+holiday|love\\s+actually|white\\s+christmas|klaus|arthur\\s+christmas|rudolph|frosty\\s+the\\s+snowman|nutcracker|orašar)\\b)"
        )
    }

    override fun onConfigure(db: SQLiteDatabase) {
        super.onConfigure(db)
        try {
            db.enableWriteAheadLogging()
        } catch (_: Exception) {
        }
    }

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS catalog (
                archive_id TEXT PRIMARY KEY,
                base_id TEXT NOT NULL,
                row_id INTEGER NOT NULL DEFAULT 0,
                tmdb_id INTEGER NOT NULL DEFAULT 0,
                title TEXT NOT NULL,
                title_lower TEXT NOT NULL,
                dedup_key TEXT NOT NULL,
                media_type TEXT NOT NULL,
                genres_pipe TEXT NOT NULL,
                release_year INTEGER NOT NULL DEFAULT 0,
                rating REAL NOT NULL DEFAULT 0.0,
                popularity_score REAL NOT NULL DEFAULT 0.0,
                display_score REAL NOT NULL DEFAULT 0.0,
                poster_url TEXT NOT NULL DEFAULT '',
                backdrop_url TEXT NOT NULL DEFAULT '',
                stream_url TEXT NOT NULL DEFAULT '',
                is_featured INTEGER NOT NULL DEFAULT 0,
                is_adult INTEGER NOT NULL DEFAULT 0,
                is_animated INTEGER NOT NULL DEFAULT 0,
                is_short_cartoon INTEGER NOT NULL DEFAULT 0,
                is_disney INTEGER NOT NULL DEFAULT 0,
                is_ex_yu INTEGER NOT NULL DEFAULT 0,
                is_christmas INTEGER NOT NULL DEFAULT 0,
                is_allowed_region INTEGER NOT NULL DEFAULT 1,
                tmdb_runtime INTEGER NOT NULL DEFAULT 0,
                archive_runtime INTEGER NOT NULL DEFAULT 0,
                original_language TEXT NOT NULL DEFAULT '',
                production_countries TEXT NOT NULL DEFAULT ''
            )
            """.trimIndent()
        )
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_cat_base_id ON catalog(base_id)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_cat_stream ON catalog(stream_url)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_cat_tmdb ON catalog(media_type, tmdb_id)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_cat_browse ON catalog(media_type, is_adult, is_animated, is_allowed_region, display_score DESC)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_cat_title_lower ON catalog(title_lower)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_cat_year ON catalog(media_type, release_year)")

        db.execSQL(
            """
            CREATE TABLE IF NOT EXISTS meta_flags (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            )
            """.trimIndent()
        )
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) {
        db.execSQL("DROP TABLE IF EXISTS catalog")
        db.execSQL("DROP TABLE IF EXISTS meta_flags")
        onCreate(db)
    }

    fun getTotalCount(): Int {
        return try {
            readableDatabase.rawQuery("SELECT COUNT(*) FROM catalog", null).use { c ->
                if (c.moveToFirst()) c.getInt(0) else 0
            }
        } catch (_: Exception) {
            0
        }
    }

    fun isFullDatasetStored(): Boolean {
        return getFlag("is_full_dataset") == "1" && getTotalCount() > 1500
    }

    fun getFlag(key: String): String? {
        return try {
            readableDatabase.rawQuery("SELECT v FROM meta_flags WHERE k = ? LIMIT 1", arrayOf(key)).use { c ->
                if (c.moveToFirst()) c.getString(0) else null
            }
        } catch (_: Exception) {
            null
        }
    }

    fun setFlag(key: String, value: String) {
        try {
            val cv = ContentValues().apply {
                put("k", key)
                put("v", value)
            }
            writableDatabase.insertWithOnConflict("meta_flags", null, cv, SQLiteDatabase.CONFLICT_REPLACE)
        } catch (_: Exception) {
        }
    }

    fun deleteByArchiveId(archiveId: String) {
        val cleanId = archiveId.substringBefore(",tmdb-").trim()
        try {
            writableDatabase.delete("catalog", "archive_id = ? OR base_id = ?", arrayOf(archiveId, cleanId))
        } catch (_: Exception) {
        }
    }

    fun getByArchiveId(archiveId: String): SupabaseCatalogItem? {
        val cleanId = archiveId.substringBefore(",tmdb-").trim()
        return try {
            val exact = readableDatabase.rawQuery(
                "SELECT * FROM catalog WHERE archive_id = ? LIMIT 1",
                arrayOf(archiveId)
            ).use { c ->
                if (c.moveToFirst()) cursorToItem(c) else null
            }
            if (exact != null) return exact
            readableDatabase.rawQuery(
                "SELECT * FROM catalog WHERE base_id = ? LIMIT 1",
                arrayOf(cleanId)
            ).use { c ->
                if (c.moveToFirst()) cursorToItem(c) else null
            }
        } catch (_: Exception) {
            null
        }
    }

    fun getByStreamUrl(streamUrl: String): SupabaseCatalogItem? {
        if (streamUrl.isBlank()) return null
        return try {
            readableDatabase.rawQuery(
                "SELECT * FROM catalog WHERE stream_url = ? LIMIT 1",
                arrayOf(streamUrl)
            ).use { c ->
                if (c.moveToFirst()) cursorToItem(c) else null
            }
        } catch (_: Exception) {
            null
        }
    }

    fun getByTmdbId(mediaType: String, tmdbId: Int): List<SupabaseCatalogItem> {
        if (tmdbId <= 0) return emptyList()
        val out = ArrayList<SupabaseCatalogItem>(4)
        try {
            readableDatabase.rawQuery(
                "SELECT * FROM catalog WHERE media_type = ? AND tmdb_id = ? ORDER BY display_score DESC",
                arrayOf(mediaType, tmdbId.toString())
            ).use { c ->
                while (c.moveToNext()) out.add(cursorToItem(c))
            }
        } catch (_: Exception) {
        }
        return out
    }

    fun queryCatalog(
        whereClause: String,
        whereArgs: Array<String> = emptyArray(),
        orderBy: String = "display_score DESC",
        limit: Int = 50,
        offset: Int = 0
    ): List<SupabaseCatalogItem> {
        val out = ArrayList<SupabaseCatalogItem>(limit.coerceIn(1, 200))
        val sql = buildString {
            append("SELECT * FROM catalog")
            if (whereClause.isNotBlank()) {
                append(" WHERE ").append(whereClause)
            }
            if (orderBy.isNotBlank()) {
                append(" ORDER BY ").append(orderBy)
            }
            if (limit > 0) {
                append(" LIMIT ").append(limit)
                if (offset > 0) append(" OFFSET ").append(offset)
            }
        }
        try {
            readableDatabase.rawQuery(sql, whereArgs).use { c ->
                while (c.moveToNext()) {
                    out.add(cursorToItem(c))
                }
            }
        } catch (_: Exception) {
        }
        return out
    }

    fun countCatalog(whereClause: String, whereArgs: Array<String> = emptyArray()): Int {
        val sql = if (whereClause.isNotBlank()) {
            "SELECT COUNT(*) FROM catalog WHERE $whereClause"
        } else {
            "SELECT COUNT(*) FROM catalog"
        }
        return try {
            readableDatabase.rawQuery(sql, whereArgs).use { c ->
                if (c.moveToFirst()) c.getInt(0) else 0
            }
        } catch (_: Exception) {
            0
        }
    }

    private val dbWriteLock = Any()

    private fun createCatalogTableSql(tableName: String): String {
        return """
            CREATE TABLE IF NOT EXISTS $tableName (
                archive_id TEXT PRIMARY KEY,
                base_id TEXT NOT NULL,
                row_id INTEGER NOT NULL DEFAULT 0,
                tmdb_id INTEGER NOT NULL DEFAULT 0,
                title TEXT NOT NULL,
                title_lower TEXT NOT NULL,
                dedup_key TEXT NOT NULL,
                media_type TEXT NOT NULL,
                genres_pipe TEXT NOT NULL,
                release_year INTEGER NOT NULL DEFAULT 0,
                rating REAL NOT NULL DEFAULT 0.0,
                popularity_score REAL NOT NULL DEFAULT 0.0,
                display_score REAL NOT NULL DEFAULT 0.0,
                poster_url TEXT NOT NULL DEFAULT '',
                backdrop_url TEXT NOT NULL DEFAULT '',
                stream_url TEXT NOT NULL DEFAULT '',
                is_featured INTEGER NOT NULL DEFAULT 0,
                is_adult INTEGER NOT NULL DEFAULT 0,
                is_animated INTEGER NOT NULL DEFAULT 0,
                is_short_cartoon INTEGER NOT NULL DEFAULT 0,
                is_disney INTEGER NOT NULL DEFAULT 0,
                is_ex_yu INTEGER NOT NULL DEFAULT 0,
                is_christmas INTEGER NOT NULL DEFAULT 0,
                is_allowed_region INTEGER NOT NULL DEFAULT 1,
                tmdb_runtime INTEGER NOT NULL DEFAULT 0,
                archive_runtime INTEGER NOT NULL DEFAULT 0,
                original_language TEXT NOT NULL DEFAULT '',
                production_countries TEXT NOT NULL DEFAULT ''
            )
        """.trimIndent()
    }

    private fun createCatalogIndexesSql(db: SQLiteDatabase) {
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_cat_base_id ON catalog(base_id)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_cat_stream ON catalog(stream_url)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_cat_tmdb ON catalog(media_type, tmdb_id)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_cat_browse ON catalog(media_type, is_adult, is_animated, is_allowed_region, display_score DESC)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_cat_title_lower ON catalog(title_lower)")
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_cat_year ON catalog(media_type, release_year)")
    }

    fun replaceCatalogStreamed(
        isFullDataset: Boolean,
        streamConsumer: (insertCallback: (SupabaseCatalogItem) -> Unit) -> Int
    ): Int = synchronized(dbWriteLock) {
        val db = writableDatabase
        val seenDedupKeys = HashSet<String>(16384)
        val seenTmdbParts = HashSet<String>(8192)
        var insertedCount = 0

        db.beginTransaction()
        try {
            db.execSQL("DROP TABLE IF EXISTS catalog_staging")
            db.execSQL(createCatalogTableSql("catalog_staging"))

            val stmt: SQLiteStatement = db.compileStatement(
                """
                INSERT OR REPLACE INTO catalog_staging (
                    archive_id, base_id, row_id, tmdb_id, title, title_lower, dedup_key,
                    media_type, genres_pipe, release_year, rating, popularity_score, display_score,
                    poster_url, backdrop_url, stream_url, is_featured, is_adult, is_animated,
                    is_short_cartoon, is_disney, is_ex_yu, is_christmas, is_allowed_region,
                    tmdb_runtime, archive_runtime, original_language, production_countries
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """.trimIndent()
            )

            streamConsumer { item ->
                if (!item.isValid) return@streamConsumer
                val rawBlob = "${item.title} ${item.archiveId} ${item.genres.joinToString(" ")}"
                if (BLOCKED_MALE_GAY_REGEX.containsMatchIn(rawBlob)) return@streamConsumer

                val tmdbPart = item.archiveId.substringAfter(",tmdb-", "").trim()
                if (tmdbPart.isNotEmpty() && !seenTmdbParts.add(tmdbPart)) {
                    return@streamConsumer
                }
                val cleanTitle = YEAR_PAREN_REGEX.replace(item.title.lowercase(Locale.ROOT), "")
                    .replace(NON_ALNUM_REGEX, "")
                val dedupKey = "${item.mediaType}:${cleanTitle}_${item.releaseYear}"
                if (!seenDedupKeys.add(dedupKey)) {
                    return@streamConsumer
                }

                val baseId = item.archiveId.substringBefore(",tmdb-").trim()
                val titleLower = item.title.lowercase(Locale.ROOT)
                val genresPipe = if (item.genres.isEmpty()) "" else "|" + item.genres.joinToString("|") + "|"
                val genresLower = genresPipe.lowercase(Locale.ROOT)

                val isAdult = item.genres.any { g ->
                    val gl = g.lowercase(Locale.ROOT)
                    gl.contains("18+") || gl.contains("erotsk") || gl.contains("erotic")
                } || ADULT_KEYWORDS.any { "${item.title} ${item.archiveId}".lowercase(Locale.ROOT).contains(it) }

                val isAnimated = item.genres.any { it.lowercase(Locale.ROOT) in ANIM_GENRES } ||
                    (item.tmdbId <= 0 && (titleLower.contains("cartoon") || titleLower.contains("crtić") || titleLower.contains("disney") || titleLower.contains("pixar")))

                val isShortCartoon = isAnimated && (
                    item.genres.any {
                        it.equals("Klasični crtići", ignoreCase = true) ||
                            it.equals("Disney kratki crtići", ignoreCase = true)
                    } || item.title.contains("kratki", ignoreCase = true)
                )

                if (isAnimated && SHORT_CARTOON_NOISE_REGEX.containsMatchIn("${item.title} ${item.archiveId} ${item.streamUrl}")) {
                    return@streamConsumer
                }

                val isDisney = item.genres.any {
                    it.equals("Disney i Pixar klasici", ignoreCase = true) ||
                        it.equals("Disney kratki crtići", ignoreCase = true)
                } || (item.tmdbId <= 0 && (titleLower.contains("disney") || titleLower.contains("pixar") || titleLower.contains("mickey") || titleLower.contains("donald duck")))

                val isExYu = item.genres.any { it.lowercase(Locale.ROOT) in EX_YU_GENRES } ||
                    item.originalLanguage in setOf("hr", "sr", "bs", "sl", "mk", "sh") ||
                    genresLower.contains("ex-yu")

                val isChristmas = item.genres.any { it.equals("Božićni", ignoreCase = true) } ||
                    CHRISTMAS_REGEX.containsMatchIn("${item.title} ${item.archiveId}")

                val lang = item.originalLanguage.trim().lowercase(Locale.ROOT)
                val countries = item.productionCountries.map { it.trim().uppercase(Locale.ROOT) }
                val langOk = lang in ALLOWED_LANGS
                val countryOk = countries.any { it in ALLOWED_COUNTRIES }
                val isAllowedRegion = when {
                    isExYu -> true
                    NON_LATIN_REGEX.containsMatchIn(item.title) -> false
                    lang == "pt" && "BR" in countries && "PT" !in countries -> false
                    lang in BANNED_LANGS -> false
                    countries.any { it in BANNED_COUNTRIES } && !(langOk && countryOk) -> false
                    item.tmdbId > 0 && item.rating >= 7.3 && item.popularityScore >= 800.0 -> true
                    lang.isNotEmpty() || countries.isNotEmpty() -> (lang.isEmpty() || langOk) && (countries.isEmpty() || countryOk)
                    else -> item.popularityScore >= 2500.0
                }

                val displayScore = computeDisplayScore(item, isExYu, isAllowedRegion)

                stmt.clearBindings()
                stmt.bindString(1, item.archiveId)
                stmt.bindString(2, baseId)
                stmt.bindLong(3, item.id)
                stmt.bindLong(4, item.tmdbId.toLong())
                stmt.bindString(5, item.title)
                stmt.bindString(6, titleLower)
                stmt.bindString(7, dedupKey)
                stmt.bindString(8, item.mediaType)
                stmt.bindString(9, genresPipe)
                stmt.bindLong(10, item.releaseYear.toLong())
                stmt.bindDouble(11, item.rating)
                stmt.bindDouble(12, item.popularityScore)
                stmt.bindDouble(13, displayScore)
                stmt.bindString(14, item.posterUrl)
                stmt.bindString(15, item.backdropUrl)
                stmt.bindString(16, item.streamUrl)
                stmt.bindLong(17, if (item.isFeatured) 1L else 0L)
                stmt.bindLong(18, if (isAdult) 1L else 0L)
                stmt.bindLong(19, if (isAnimated) 1L else 0L)
                stmt.bindLong(20, if (isShortCartoon) 1L else 0L)
                stmt.bindLong(21, if (isDisney) 1L else 0L)
                stmt.bindLong(22, if (isExYu) 1L else 0L)
                stmt.bindLong(23, if (isChristmas) 1L else 0L)
                stmt.bindLong(24, if (isAllowedRegion) 1L else 0L)
                stmt.bindLong(25, item.tmdbRuntime.toLong())
                stmt.bindLong(26, item.archiveRuntime.toLong())
                stmt.bindString(27, lang)
                stmt.bindString(28, countries.joinToString(","))
                stmt.executeInsert()
                insertedCount++
            }

            if (insertedCount > 0) {
                db.execSQL("DROP TABLE IF EXISTS catalog")
                db.execSQL("ALTER TABLE catalog_staging RENAME TO catalog")
                createCatalogIndexesSql(db)
                val flagStmt = db.compileStatement("INSERT OR REPLACE INTO meta_flags(k, v) VALUES(?, ?)")
                flagStmt.bindString(1, "is_full_dataset")
                flagStmt.bindString(2, if (isFullDataset) "1" else "0")
                flagStmt.executeInsert()
                db.setTransactionSuccessful()
            } else {
                db.execSQL("DROP TABLE IF EXISTS catalog_staging")
            }
        } finally {
            db.endTransaction()
        }
        return insertedCount
    }

    private fun computeDisplayScore(item: SupabaseCatalogItem, isExYu: Boolean, isAllowedRegion: Boolean): Double {
        if (!isAllowedRegion) {
            return -500_000.0 + (item.rating * 50.0)
        }
        val obscurePenalty = if (!isExYu && item.popularityScore < 300.0) -18_000.0 else 0.0
        val eraBoost = when {
            item.releaseYear >= 2021 -> 4_500.0
            item.releaseYear >= 2015 -> 3_600.0
            item.releaseYear >= 2005 -> 2_700.0
            item.releaseYear >= 1995 -> 1_900.0
            item.releaseYear >= 1980 -> 1_100.0
            item.releaseYear >= 1970 -> 400.0
            else -> -4_500.0
        }
        val langBonus = when {
            isExYu -> 2_200.0
            item.originalLanguage == "en" -> 1_800.0
            item.originalLanguage in ALLOWED_LANGS -> 1_200.0
            else -> 0.0
        }
        return (item.rating * 1_100.0) + eraBoost + langBonus + (item.popularityScore * 1.35) + obscurePenalty
    }

    private fun cursorToItem(c: Cursor): SupabaseCatalogItem {
        val genresPipe = c.getString(8) ?: ""
        val genres = if (genresPipe.length > 2) {
            genresPipe.trim('|').split('|').filter { it.isNotBlank() }
        } else {
            emptyList()
        }
        val countriesRaw = c.getString(27) ?: ""
        val countries = if (countriesRaw.isNotBlank()) {
            countriesRaw.split(',').filter { it.isNotBlank() }
        } else {
            emptyList()
        }
        return SupabaseCatalogItem(
            id = c.getLong(2),
            archiveId = c.getString(0) ?: "",
            tmdbId = c.getInt(3),
            title = c.getString(4) ?: "",
            mediaType = c.getString(7) ?: "movie",
            genres = genres,
            releaseYear = c.getInt(9),
            rating = c.getDouble(10),
            popularityScore = c.getDouble(11),
            descriptionHr = "",
            posterUrl = c.getString(13) ?: "",
            backdropUrl = c.getString(14) ?: "",
            streamUrl = c.getString(15) ?: "",
            episodes = emptyList(),
            isFeatured = c.getInt(16) == 1,
            isValid = true,
            tmdbRuntime = c.getInt(24),
            archiveRuntime = c.getInt(25),
            originalLanguage = c.getString(26) ?: "",
            productionCountries = countries
        )
    }
}
