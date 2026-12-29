package local.dispatch.assistant

import android.content.Context
import java.net.URI
import java.net.URISyntaxException
import java.net.URLDecoder
import java.util.Locale

/** Where Dispatch is: the companion site's address and its token, kept in the app's private storage. */
data class Site(val base: String, val token: String) {
    companion object {
        private const val PREFS = "site"

        fun load(ctx: Context): Site? {
            val p = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            val base = p.getString("base", null) ?: return null
            val token = p.getString("token", null) ?: return null
            return Site(base, token)
        }

        fun save(ctx: Context, site: Site) {
            ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
                .putString("base", site.base).putString("token", site.token).apply()
        }

        fun forget(ctx: Context) {
            ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().clear().apply()
        }

        /** The companion site's link as it is shared (https://notes.example.com/?token=...), pasted or scanned -> the site,
         *  or null if it isn't one. Only https: the token must not cross a network in the clear. Any host will do here:
         *  SetupActivity shows it and asks before it is saved or sent anything. */
        fun parse(link: String): Site? {
            val uri = try { URI(link.trim()) } catch (_: URISyntaxException) { return null }
            val host = uri.host?.lowercase(Locale.ROOT) ?: return null
            if (!uri.scheme.equals("https", ignoreCase = true) || uri.rawUserInfo != null) return null
            val value = uri.rawQuery.orEmpty().split("&").firstOrNull { it.startsWith("token=") } ?: return null
            val token = try { URLDecoder.decode(value.removePrefix("token="), "UTF-8").trim() } catch (_: IllegalArgumentException) { return null }
            if (token.isEmpty()) return null
            val port = if (uri.port > 0 && uri.port != 443) ":${uri.port}" else ""
            return Site("https://$host$port", token)
        }
    }

    /** Whether link may take this site's place: only the same site, with another token. This phone's microphone goes to
     *  one site, until it is forgotten in the app. */
    fun allows(link: Site) = link.base == base
}
