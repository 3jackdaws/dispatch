package local.dispatch.assistant

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.os.SystemClock
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/** Plays the replies and chimes Dispatch sends on the session's stream: 16-bit mono PCM pieces, each at its own sample
 *  rate (speech at 24 kHz, chimes at the sound's rate), one after another. */
class Player {
    private class Piece(val sr: Int, val pcm: ShortArray, val gen: Int)

    private val queue = LinkedBlockingQueue<Piece>()
    @Volatile private var gen = 0 // a cut drops every piece queued before it
    @Volatile private var endsAt = 0L // when what was written has played (elapsedRealtime, ms)
    @Volatile private var running = true
    private var track: AudioTrack? = null
    private var trackSr = 0
    private val lock = Any()

    private val thread = Thread({ loop() }, "player").apply { start() }

    /** Whether something is playing or waiting to: the microphone isn't sent meanwhile, so it doesn't hear it. */
    val playing: Boolean get() = queue.isNotEmpty() || SystemClock.elapsedRealtime() < endsAt

    fun play(sr: Int, pcm: ShortArray) {
        if (sr in 8000..96000 && pcm.isNotEmpty()) queue.add(Piece(sr, pcm, gen))
    }

    /** Stop: what is queued and what the track has buffered are dropped. */
    fun cut() {
        gen++
        queue.clear()
        synchronized(lock) {
            track?.let { it.pause(); it.flush(); it.play() }
        }
        endsAt = 0
    }

    fun release() {
        running = false
        cut()
        thread.interrupt()
        synchronized(lock) {
            track?.release()
            track = null
        }
    }

    private fun loop() {
        while (running) {
            val p = try { queue.poll(500, TimeUnit.MILLISECONDS) } catch (_: InterruptedException) { null } ?: continue
            if (p.gen != gen) continue
            if (track != null && trackSr != p.sr) { // a new rate: the last piece at the old one plays out first
                val wait = endsAt - SystemClock.elapsedRealtime()
                if (wait > 0) try { Thread.sleep(wait) } catch (_: InterruptedException) { continue }
                if (p.gen != gen) continue
            }
            val t = synchronized(lock) {
                if (!running) return
                if (track == null || trackSr != p.sr) {
                    track?.release()
                    track = newTrack(p.sr)
                    trackSr = p.sr
                }
                track!!
            }
            endsAt = maxOf(endsAt, SystemClock.elapsedRealtime() + 150) + p.pcm.size * 1000L / p.sr
            t.write(p.pcm, 0, p.pcm.size) // blocks while the track's buffer is full, so the pieces keep their pace
        }
    }

    private fun newTrack(sr: Int): AudioTrack {
        val min = AudioTrack.getMinBufferSize(sr, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT)
        return AudioTrack.Builder()
            .setAudioAttributes(AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_ASSISTANT)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .build())
            .setAudioFormat(AudioFormat.Builder()
                .setSampleRate(sr)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .build())
            .setBufferSizeInBytes(maxOf(min * 2, sr / 2)) // about 0.25 s
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()
            .apply { play() }
    }
}
