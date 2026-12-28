package local.dispatch.assistant

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SiteTest {
    @Test
    fun aSetupLink() {
        val site = Site("https://notes.example.com", "tok-1_a")
        assertEquals(site, Site.parse("https://notes.example.com/?token=tok-1_a"))
        assertEquals(site, Site.parse(" https://Notes.Example.com:443/?x=1&token=tok-1_a#/agent "))
        assertEquals("https://notes.example.com:8443", Site.parse("https://notes.example.com:8443/?token=t")?.base)
    }

    @Test
    fun anythingElseIsNot() {
        for (link in listOf("", "hello", "http://notes.example.com/?token=t", "https://notes.example.com/", "https://?token=t",
            "https://notes.example.com/?token=", "https://notes.example.com/?token=%zz", "https://me:pw@notes.example.com/?token=t",
            "https://notes.example.com@evil.example/?token=t", "https://notes.example.com\\@evil.example/?token=t",
            "javascript:alert(1)?token=t")) assertNull(link, Site.parse(link))
    }

    @Test
    fun onceSetOnlyTheSameSite() {
        val site = Site("https://notes.example.com", "old")
        assertTrue(site.allows(Site.parse("https://notes.example.com/?token=new")!!))
        assertFalse(site.allows(Site.parse("https://evil.example/?token=new")!!))
        assertFalse(site.allows(Site.parse("https://notes.example.com:8443/?token=new")!!))
    }
}
