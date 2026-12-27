package local.dispatch.assistant

import kotlin.math.log10
import kotlin.math.sqrt

/** When the speech has ended, for talking hands-free (nothing held): from the microphone's level block by block, speech
 *  is a block well above the room's noise (which it follows while nobody speaks), and the prompt ends after
 *  END_SILENCE_MS of quiet once there has been some. Dispatch's transcript counts too (transcribed): the level misses
 *  quiet speech that Dispatch hears, and it must never call "nothing" what Dispatch is showing. Dispatch's own voice
 *  detection still decides what was said; this only decides when to let go of the talk button. */
class Listen(private val blockMs: Int) {
    enum class Verdict { GOING, ENDED, NOTHING }

    companion object {
        const val SPEECH_DB = 10.0 // a block this far above the noise floor is speech
        const val MIN_SPEECH_DBFS = -55.0 // and at least this loud
        const val HEARD_MS = 300 // this much speech before a pause can end the prompt
        const val END_SILENCE_MS = 2500 // the pause that ends it (a backstop: holding the button doesn't end on one)
        const val NOTHING_MS = 7000 // no speech in this long: nothing to send
        const val MAX_MS = 60_000 // a prompt is sent after this long, whatever

        fun dbfs(block: ShortArray, n: Int = block.size): Double {
            var sum = 0.0
            for (i in 0 until n) sum += block[i].toDouble() * block[i]
            val rms = sqrt(sum / maxOf(n, 1)) / 32768.0
            return 20 * log10(maxOf(rms, 1e-6))
        }
    }

    private var floor = Double.NaN
    private var speechMs = 0
    private var quietMs = 0
    private var elapsedMs = 0

    val heard: Boolean get() = speechMs >= HEARD_MS

    /** Dispatch transcribed more of what's being said: that is speech, heard now. */
    fun transcribed() {
        speechMs = maxOf(speechMs, HEARD_MS)
        quietMs = 0
    }

    fun feed(db: Double): Verdict {
        elapsedMs += blockMs
        if (floor.isNaN() || db < floor) floor = db
        val speech = db > floor + SPEECH_DB && db > MIN_SPEECH_DBFS
        if (speech) {
            speechMs += blockMs
            quietMs = 0
        } else {
            floor = 0.95 * floor + 0.05 * db // the room's noise, as it changes
            quietMs += blockMs
        }
        return when {
            heard && quietMs >= END_SILENCE_MS -> Verdict.ENDED
            elapsedMs >= MAX_MS -> if (heard) Verdict.ENDED else Verdict.NOTHING
            !heard && elapsedMs >= NOTHING_MS -> Verdict.NOTHING
            else -> Verdict.GOING
        }
    }
}
