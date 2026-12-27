package local.dispatch.assistant

import android.content.Context
import android.net.Uri

/** Where Dispatch is: the notes site's address and its token, kept in the app's private storage. */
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

        /** The notes site's link as it is shared (https://host/?token=...) -> the site, or null if it isn't one. Only
         *  https: the token must not cross a network in the clear. */
        fun parse(link: String): Site? {
            val uri = Uri.parse(link.trim())
            if (uri.scheme != "https" || uri.host.isNullOrEmpty()) return null
            val token = uri.getQueryParameter("token")?.trim().orEmpty()
            if (token.isEmpty()) return null
            val port = if (uri.port > 0) ":${uri.port}" else ""
            return Site("https://${uri.host}$port", token)
        }
    }
}
