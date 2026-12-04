private fun fetchMirrorJsonObject(): JSONObject? {
        val mirrorUrl = BuildConfig.MIRROR_URL.trim()
        val mirrorKey = BuildConfig.MIRROR_API_KEY.trim()
        if (mirrorUrl.isBlank() || mirrorKey.isBlank()) return null

        var conn: HttpURLConnection? = null
        return try {
            conn = (URL(mirrorUrl).openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 5_000
                readTimeout = 10_000
                setRequestProperty("X-App-Key", mirrorKey)
                setRequestProperty("Accept", "application/json, application/gzip, */*")
            }
            val code = conn.responseCode
            if (code !in 200..299) {
                return null
            }
            val buffered = conn.inputStream.buffered()
            buffered.mark(2)
            val b1 = buffered.read()
            val b2 = buffered.read()
            buffered.reset()

            val isGzipMagic = (b1 == 0x1f && b2 == 0x8b) ||
                (conn.contentEncoding?.contains("gzip", ignoreCase = true) == true) ||
                mirrorUrl.endsWith(".gz", ignoreCase = true)

            val stream = if (isGzipMagic) {
                GZIPInputStream(buffered)
            } else {
                buffered
            }
            val body = stream.bufferedReader(Charsets.UTF_8).use { it.readText() }
            JSONObject(body)
        } catch (_: Exception) {
            null
        } finally {
            try { conn?.disconnect() } catch (_: Exception) {}
        }
    }
