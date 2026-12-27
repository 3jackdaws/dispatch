package local.dispatch.assistant

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ListenTest {
    private val blockMs = 160

    /** Feeds levels (dBFS), one a block, until a verdict other than GOING -> (that verdict, the block it came at). */
    private fun run(listen: Listen, levels: List<Double>): Pair<Listen.Verdict, Int> {
        levels.forEachIndexed { i, db ->
            val v = listen.feed(db)
            if (v != Listen.Verdict.GOING) return v to i
        }
        return Listen.Verdict.GOING to -1
    }

    private fun blocks(ms: Int, db: Double) = List(ms / blockMs) { db }

    @Test
    fun speechThenAPauseEndsThePrompt() {
        val listen = Listen(blockMs)
        val levels = blocks(480, -60.0) + blocks(1600, -30.0) + blocks(5000, -60.0)
        val (verdict, at) = run(listen, levels)
        assertEquals(Listen.Verdict.ENDED, verdict)
        // 3 quiet + 10 speech blocks, then the pause: ended once END_SILENCE_MS of it has passed
        assertEquals(3 + 10 + (Listen.END_SILENCE_MS + blockMs - 1) / blockMs - 1, at)
    }

    @Test
    fun shortPausesBetweenWordsDontEndIt() {
        val listen = Listen(blockMs)
        val words = (blocks(640, -30.0) + blocks(640, -60.0)).let { w -> w + w + w + w }
        val (verdict, _) = run(listen, blocks(320, -60.0) + words)
        assertEquals(Listen.Verdict.GOING, verdict)
        assertTrue(listen.heard)
    }

    @Test
    fun aClickIsNotSpeechAndSilenceSendsNothing() {
        val listen = Listen(blockMs)
        val (verdict, at) = run(listen, blocks(480, -60.0) + blocks(160, -20.0) + blocks(20_000, -60.0))
        assertEquals(Listen.Verdict.NOTHING, verdict)
        assertEquals((Listen.NOTHING_MS + blockMs - 1) / blockMs - 1, at)
        assertFalse(listen.heard)
    }

    @Test
    fun speechFromTheFirstBlockIsHeardOnceTheRoomIsKnown() {
        val listen = Listen(blockMs)
        val levels = blocks(800, -28.0) + blocks(160, -62.0) + blocks(800, -28.0) + blocks(3000, -62.0)
        assertEquals(Listen.Verdict.ENDED, run(listen, levels).first)
    }

    @Test
    fun aQuietRoomStillNeedsSpeechAboveTheMinimum() {
        val listen = Listen(blockMs)
        val (verdict, _) = run(listen, blocks(480, -90.0) + blocks(8000, -70.0))
        assertEquals(Listen.Verdict.NOTHING, verdict) // 20 dB over a silent room, but under MIN_SPEECH_DBFS
    }

    @Test
    fun levels() {
        assertEquals(-6.02, Listen.dbfs(ShortArray(100) { 16384 }), 0.01)
        assertEquals(-120.0, Listen.dbfs(ShortArray(100)), 0.01)
    }
}
