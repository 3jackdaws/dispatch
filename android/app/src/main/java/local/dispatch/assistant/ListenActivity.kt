package local.dispatch.assistant

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Typeface
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.os.VibrationEffect
import android.os.Vibrator
import android.util.Base64
import android.view.Gravity
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger

/** Press and hold the side button, talk, and Dispatch hears it on the phone endpoint, as if the notes app's talk button
 *  were held: the session's stream opens, the talk button goes down, the microphone is sent, and when the speech ends
 *  (Listen) the button comes up and Dispatch sends what was said. The reply is spoken on this endpoint, so it comes back
 *  on the same stream and plays here; the screen closes a moment after it ends. Closing the screen ends the session, as
 *  backgrounding the page does; a reply that comes later is kept by Dispatch for the next session (in this app or the
 *  page). */
class ListenActivity : Activity() {
    private enum class Phase { LISTENING, SENDING, WAITING, SPEAKING, DONE }

    companion object {
        const val RATE = 16000
        const val BLOCK = 2560 // samples a read (160 ms), as the page's worklet sends them
        const val PER_POST = 2 // blocks in each audio POST (320 ms)
        const val EARLY_BLOCKS = 15 // kept while the session opens (2.4 s), sent at once when it has
        const val MAX_QUEUED = 8 // audio POSTs waiting before new audio is dropped
        const val SPEECH_SR = 24000 // Dispatch's speech (a chime comes at its sound's own rate)
        const val SENDING_MS = 15_000L // the button is up but nothing was submitted in this long: nothing was
        const val REPLY_MS = 90_000L // no reply in this long: close (Dispatch keeps a later one for the next session)
        const val AFTER_REPLY_MS = 3000L // the screen closes this long after the reply stops
    }

    private val main = Handler(Looper.getMainLooper())
    private val posts = Executors.newSingleThreadExecutor() // in order: the button's down, the audio, then its up
    private val queued = AtomicInteger()
    private val player = Player()
    private lateinit var dispatch: Dispatch
    private lateinit var statusView: TextView
    private lateinit var heardView: TextView
    private lateinit var button: Button

    @Volatile private var alive = true
    @Volatile private var sid: String? = null
    @Volatile private var down = false // the talk button is down on Dispatch's side: audio may go
    @Volatile private var recording = false
    @Volatile private var phase = Phase.LISTENING
    @Volatile private var phaseAt = 0L
    @Volatile private var lastSpeechAt = 0L
    private var conn: HttpURLConnection? = null
    private var focus: AudioFocusRequest? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setShowWhenLocked(true)
        setTurnScreenOn(true)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        val site = Site.load(this)
        if (site == null || checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            startActivity(Intent(this, SetupActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            finish()
            return
        }
        dispatch = Dispatch(site)
        buildUi()
        holdAudioFocus()
        Thread({ stream() }, "events").start()
        talk()
        main.post(tick)
    }

    /** The side button again while this is open: send now if listening, or talk again. */
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        press()
    }

    override fun onStop() {
        super.onStop()
        if (!isChangingConfigurations) finish() // put away or locked: the session ends, as the page's does
    }

    override fun onDestroy() {
        super.onDestroy()
        if (!::dispatch.isInitialized) return
        alive = false
        recording = false
        main.removeCallbacksAndMessages(null)
        val s = sid
        if (s != null && phase == Phase.LISTENING) posts.execute { runCatching { dispatch.control(s, "off") } }
        posts.execute { runCatching { conn?.disconnect() } } // closing the stream ends the session on Dispatch's side
        posts.shutdown()
        player.release()
        focus?.let { getSystemService(AudioManager::class.java).abandonAudioFocusRequest(it) }
    }

    // ---- the screen ---------------------------------------------------------------------------------------------

    private fun buildUi() {
        val pad = (20 * resources.displayMetrics.density).toInt()
        statusView = TextView(this).apply {
            textSize = 22f
            setTypeface(typeface, Typeface.BOLD)
            text = "Listening…"
        }
        heardView = TextView(this).apply {
            textSize = 16f
            setPadding(0, pad / 2, 0, pad)
            minLines = 2
        }
        val close = Button(this).apply {
            text = "Close"
            setOnClickListener { finish() }
        }
        button = Button(this).apply {
            text = "Send"
            setOnClickListener { press() }
        }
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.END
            addView(close)
            addView(button)
        }
        setContentView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad / 2)
            addView(statusView)
            addView(heardView)
            addView(row)
        }, ViewGroup.LayoutParams((340 * resources.displayMetrics.density).toInt(), ViewGroup.LayoutParams.WRAP_CONTENT))
    }

    private fun show(status: String?, heard: String? = null) = main.post {
        if (status != null) statusView.text = status
        if (heard != null) heardView.text = heard
        button.text = if (phase == Phase.LISTENING) "Send" else "Talk again"
    }

    private fun setPhase(p: Phase) {
        phase = p
        phaseAt = SystemClock.elapsedRealtime()
    }

    private fun press() {
        if (phase == Phase.LISTENING) {
            recording = false // the recorder lets go of the button
        } else {
            player.cut()
            talk()
        }
    }

    /** Closes the screen when the exchange is over, or has waited too long. */
    private val tick = object : Runnable {
        override fun run() {
            if (!alive) return
            val now = SystemClock.elapsedRealtime()
            when (phase) {
                Phase.SENDING -> if (now - phaseAt > SENDING_MS) done("Nothing was sent")
                Phase.WAITING -> if (now - phaseAt > REPLY_MS) done("No reply yet. A later one plays next time.")
                Phase.SPEAKING -> if (!player.playing && now - lastSpeechAt > AFTER_REPLY_MS) finish()
                else -> {}
            }
            main.postDelayed(this, 250)
        }
    }

    private fun done(why: String, linger: Long = 2500) {
        setPhase(Phase.DONE)
        show(why)
        main.postDelayed({ if (phase == Phase.DONE) finish() }, linger)
    }

    private fun buzz() {
        getSystemService(Vibrator::class.java)?.vibrate(VibrationEffect.createOneShot(40, VibrationEffect.DEFAULT_AMPLITUDE))
    }

    private fun holdAudioFocus() {
        val req = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE)
            .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ASSISTANT).build())
            .build()
        getSystemService(AudioManager::class.java).requestAudioFocus(req)
        focus = req
    }

    // ---- the session --------------------------------------------------------------------------------------------

    private fun stream() {
        try {
            dispatch.events({ conn = it }, ::onEvent)
            if (alive) done("Dispatch ended the session")
        } catch (e: IOException) {
            if (alive) done(e.message?.takeIf { it.isNotBlank() } ?: "Can't reach Dispatch", 4000)
        }
    }

    private fun onEvent(ev: JSONObject) {
        when (ev.optString("event")) {
            "session" -> {
                sid = ev.optString("id")
                if (recording) pushDown()
            }
            "web" -> if (ev.optString("ended").let { it.isNotEmpty() && it == sid }) {
                sid = null
                done(ev.optString("reason").ifEmpty { "The session ended" }, 4000)
            }
            "state" -> if (ev.optString("state") == "off" && phase == Phase.LISTENING) {
                show("Off: ${ev.optString("reason").ifEmpty { "voice input is off" }}")
            }
            "transcript" -> if (phase == Phase.LISTENING || phase == Phase.SENDING) {
                show(null, (ev.optString("text") + " " + ev.optString("partial")).trim())
            }
            "submitted" -> {
                setPhase(Phase.WAITING)
                show("Sent. Waiting for the reply…", ev.optString("text"))
            }
            "refused", "error" -> show(ev.optString("message").ifEmpty { "Something went wrong" })
            "buzz" -> buzz()
            "audio" -> {
                val bytes = Base64.decode(ev.optString("pcm"), Base64.DEFAULT)
                val pcm = ShortArray(bytes.size / 2)
                ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().get(pcm)
                val sr = ev.optInt("sr", SPEECH_SR)
                player.play(sr, pcm)
                if (sr == SPEECH_SR && phase != Phase.LISTENING) {
                    lastSpeechAt = SystemClock.elapsedRealtime() + pcm.size * 1000L / sr
                    if (phase != Phase.SPEAKING) {
                        setPhase(Phase.SPEAKING)
                        show("Dispatch:")
                    }
                }
            }
            "cut" -> player.cut()
        }
    }

    /** The talk button goes down on Dispatch's side (once the session is there). A refusal ends the listening. */
    private fun pushDown() {
        val s = sid ?: return
        down = true
        posts.execute {
            val (code, body) = try { dispatch.control(s, "down") } catch (e: IOException) { 0 to JSONObject() }
            if (code != 200) {
                recording = false
                done(body.optString("error").ifEmpty { "Dispatch didn't take the talk button" }, 4000)
            }
        }
        show("Listening…")
    }

    // ---- the microphone -----------------------------------------------------------------------------------------

    /** Records at once (before the session is there: those blocks are kept and sent when it is) until the speech ends,
     *  then lets go of the talk button. */
    private fun talk() {
        setPhase(Phase.LISTENING)
        recording = true
        down = false
        show("Listening…", "")
        buzz()
        if (sid != null) pushDown()
        Thread({ record() }, "mic").start()
    }

    @SuppressLint("MissingPermission") // checked in onCreate
    private fun record() {
        val min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val rec = try {
            AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT, maxOf(min, BLOCK * 2 * 4))
        } catch (e: Exception) {
            done("The microphone isn't available", 4000)
            return
        }
        if (rec.state != AudioRecord.STATE_INITIALIZED) {
            rec.release()
            done("The microphone isn't available", 4000)
            return
        }
        val listen = Listen(BLOCK * 1000 / RATE)
        val early = ArrayDeque<ShortArray>()
        val batch = ArrayList<ShortArray>()
        var verdict = Listen.Verdict.GOING
        rec.startRecording()
        try {
            while (recording && alive && verdict == Listen.Verdict.GOING) {
                val block = ShortArray(BLOCK)
                var n = 0
                while (n < BLOCK) {
                    val got = rec.read(block, n, BLOCK - n)
                    if (got <= 0) throw IOException("read $got")
                    n += got
                }
                verdict = listen.feed(Listen.dbfs(block))
                if (player.playing) continue // a chime is playing: the phone must not send it back
                if (!down) {
                    early.addLast(block)
                    if (early.size > EARLY_BLOCKS) early.removeFirst()
                    continue
                }
                while (early.isNotEmpty()) { // what was said while the session opened: 3 blocks to a POST (15 KB)
                    batch.add(early.removeFirst())
                    if (batch.size == 3) send(batch)
                }
                batch.add(block)
                if (batch.size >= PER_POST) send(batch)
            }
        } catch (e: IOException) {
            verdict = Listen.Verdict.NOTHING
            done("The microphone stopped", 4000)
        } finally {
            rec.stop()
            rec.release()
        }
        if (!alive) return
        val s = sid
        if (verdict == Listen.Verdict.NOTHING) { // (Send pressed early still sends: Dispatch decides what was said)
            if (s != null && down) posts.execute { runCatching { dispatch.control(s, "off") } }
            if (phase == Phase.LISTENING) done("Didn't hear anything")
            return
        }
        if (s == null || !down) { // let go before the session opened: nothing reached Dispatch
            done("Couldn't reach Dispatch in time", 4000)
            return
        }
        while (early.isNotEmpty()) {
            batch.add(early.removeFirst())
            if (batch.size == 3) send(batch)
        }
        if (batch.isNotEmpty()) send(batch)
        posts.execute { runCatching { dispatch.control(s, "up", tap = false) } }
        setPhase(Phase.SENDING)
        show("Sending…")
    }

    private fun send(blocks: MutableList<ShortArray>) {
        val s = sid ?: return blocks.clear()
        val total = blocks.sumOf { it.size }
        val buf = ByteBuffer.allocate(total * 2).order(ByteOrder.LITTLE_ENDIAN)
        blocks.forEach { buf.asShortBuffer().put(it); buf.position(buf.position() + it.size * 2) }
        blocks.clear()
        if (queued.get() >= MAX_QUEUED) return // the link is behind: drop audio rather than build a backlog
        queued.incrementAndGet()
        posts.execute {
            try { runCatching { dispatch.audio(s, buf.array()) } } finally { queued.decrementAndGet() }
        }
    }
}
