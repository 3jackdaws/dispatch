package local.dispatch.assistant

import org.json.JSONObject
import java.io.BufferedReader
import java.io.IOException
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

/** The phone endpoint's routes on the companion site (docs/notes-viewer-security.md), as the companion site's page uses them
 *  (notes_viewer/static/phone.js): one event stream is the session; the microphone and the talk button are POSTs. The
 *  token goes as the site's cookie, and each POST carries the header the site asks of its controls. */
class Dispatch(private val site: Site, endpoint: String = "phone") {
    private val base = "${site.base}/api/voice/web/$endpoint"

    private fun open(url: String): HttpURLConnection =
        (URL(url).openConnection() as HttpURLConnection).apply {
            setRequestProperty("Cookie", "nv_auth=${site.token}")
            setRequestProperty("User-Agent", "DispatchAssistant/1.0 (Android)")
            connectTimeout = 8000
            instanceFollowRedirects = false // the token goes to the site that was agreed to, and nowhere else
        }

    /** Reads the session's events, calling onEvent with each, until the stream ends (or close() is called from another
     *  thread). Throws IOException with the site's error when it refuses the stream. */
    fun events(onOpen: (HttpURLConnection) -> Unit, onEvent: (JSONObject) -> Unit) {
        val conn = open("$base/events")
        conn.readTimeout = 15000 // Dispatch sends a keepalive every 2 s
        conn.setRequestProperty("Accept", "text/event-stream")
        onOpen(conn)
        try {
            val code = conn.responseCode
            if (code != 200) throw IOException(errorOf(conn, code))
            BufferedReader(InputStreamReader(conn.inputStream, Charsets.UTF_8)).use { r ->
                while (true) {
                    val line = r.readLine() ?: break
                    if (!line.startsWith("data:")) continue
                    val ev = try { JSONObject(line.substring(5)) } catch (_: Exception) { continue }
                    onEvent(ev)
                }
            }
        } finally {
            conn.disconnect()
        }
    }

    /** -> (HTTP status, the JSON reply). */
    fun control(session: String, action: String, tap: Boolean = false): Pair<Int, JSONObject> {
        val body = JSONObject().put("session", session).put("action", action).put("tap", tap)
        return post("$base/control", body.toString().toByteArray(), "application/json")
    }

    /** 16 kHz, 16-bit mono PCM, little-endian, at most 16 KB. */
    fun audio(session: String, pcm: ByteArray): Pair<Int, JSONObject> =
        post("$base/audio?session=${URLEncoder.encode(session, "UTF-8")}", pcm, "application/octet-stream")

    /** The site's Voice status, as a check that the address and token work: -> (HTTP status, the JSON reply). */
    fun status(): Pair<Int, JSONObject> {
        val conn = open("${site.base}/api/voice/status")
        conn.readTimeout = 8000
        return try { read(conn) } finally { conn.disconnect() }
    }

    /** The notes agent's current session, as the companion site's Agent page reads it (GET /api/agent: that session only):
     *  -> (HTTP status, its ETag, the JSON; null when unchanged since etag, a 304). */
    fun agent(etag: String?): Triple<Int, String?, JSONObject?> {
        val conn = open("${site.base}/api/agent")
        conn.readTimeout = 10000
        if (etag != null) conn.setRequestProperty("If-None-Match", etag)
        return try {
            val code = conn.responseCode
            if (code == 304) Triple(code, etag, null)
            else read(conn).let { (c, body) -> Triple(c, conn.getHeaderField("ETag"), body) }
        } finally {
            conn.disconnect()
        }
    }

    private fun post(url: String, body: ByteArray, type: String): Pair<Int, JSONObject> {
        val conn = open(url)
        conn.readTimeout = 10000
        conn.requestMethod = "POST"
        conn.doOutput = true
        conn.setFixedLengthStreamingMode(body.size)
        conn.setRequestProperty("Content-Type", type)
        conn.setRequestProperty("X-Notes-Viewer", "1")
        return try {
            conn.outputStream.use { it.write(body) }
            read(conn)
        } finally {
            conn.disconnect()
        }
    }

    private fun read(conn: HttpURLConnection): Pair<Int, JSONObject> {
        val code = conn.responseCode
        val stream = if (code < 400) conn.inputStream else conn.errorStream
        val text = stream?.use { it.readBytes().toString(Charsets.UTF_8) }.orEmpty()
        return code to (try { JSONObject(text) } catch (_: Exception) { JSONObject() })
    }

    private fun errorOf(conn: HttpURLConnection, code: Int): String {
        val (_, body) = try { read(conn) } catch (_: IOException) { code to JSONObject() }
        return when {
            code == 401 -> "The token was refused. Set the site again."
            body.optString("error").isNotEmpty() -> body.optString("error")
            else -> "HTTP $code"
        }
    }
}
