package local.dispatch.assistant

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.KeyguardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.content.res.ColorStateList
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.os.VibrationEffect
import android.os.Vibrator
import android.util.Base64
import android.view.Gravity
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.ViewGroup
import android.view.ViewOutlineProvider
import android.view.WindowManager
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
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

/** Press and hold the side button, talk, and Dispatch hears it on the phone endpoint, as if the companion site's talk button
 *  were held: the session's stream opens, the talk button goes down, the microphone is sent, and when the talking ends
 *  the button comes up and Dispatch sends what was said.
 *
 *  The side button's release can't be seen (Android keeps the power key from apps), so the talking ends on the screen:
 *  hold the big button (or a volume key) while talking and let go to send at once; talking hands-free, a long pause
 *  ends it as a backstop, and a tap sends. The reply is spoken on this endpoint, so it comes back on the same stream and
 *  plays here; its text comes from the notes agent's conversation (GET /api/agent) and shows as the companion site shows it.
 *  The screen stays while there is a reply to read, until a minute passes untouched, or it's closed (Close, back, or a
 *  tap outside). Closing the screen ends the session, as backgrounding the page does; a reply that comes later is kept
 *  by Dispatch for the next session (in this app or the page). */
class ListenActivity : Activity() {
    private enum class Phase { LISTENING, SENDING, WAITING, SPEAKING, READING, DONE }

    companion object {
        const val RATE = 16000
        const val BLOCK = 2560 // samples a read (160 ms), as the page's worklet sends them
        const val PER_POST = 2 // blocks in each audio POST (320 ms)
        const val EARLY_BLOCKS = 15 // kept while the session opens (2.4 s), sent at once when it has
        const val MAX_QUEUED = 8 // audio POSTs waiting before new audio is dropped
        const val SPEECH_SR = 24000 // Dispatch's speech (a chime comes at its sound's own rate)
        const val HELD_MAX_MS = 120_000L // a held prompt is sent after this long, whatever
        const val TAP_MS = 300L // a shorter press of the talk button is a tap
        const val SENDING_MS = 15_000L // the button is up but nothing was submitted in this long: nothing was
        const val REPLY_MS = 90_000L // no reply in this long: close (Dispatch keeps a later one for the next session)
        const val SPOKEN_MS = 1500L // the reply's speech has stopped this long: it's there to read
        const val UNSPOKEN_MS = 6000L // a reply that isn't spoken (no speech in this long after its text): to read
        const val READ_MS = 60_000L // the screen closes after this long untouched with the reply on it
        const val POLL_MS = 1500L // the conversation is read this often while a reply is due
    }

    private val main = Handler(Looper.getMainLooper())
    private val posts = Executors.newSingleThreadExecutor() // in order: the button's down, the audio, then its up
    private val queued = AtomicInteger()
    private val player = Player()
    private lateinit var dispatch: Dispatch
    private lateinit var web: WebView
    private lateinit var talkButton: TextView
    private var dark = false
    private var pageReady = false
    private val pending = ArrayList<String>() // calls into the page before it has loaded

    @Volatile private var alive = true
    @Volatile private var sid: String? = null
    @Volatile private var down = false // the talk button is down on Dispatch's side: audio may go
    @Volatile private var recording = false
    @Volatile private var micOpen = false // the recorder hasn't let go yet (a let-go prompt's last audio and its up)
    @Volatile private var held = false // the talk button (on screen, or a volume key) is held: no pause ends it
    @Volatile private var transcribedAt = 0L // Dispatch's latest transcript of this prompt
    @Volatile private var phase = Phase.LISTENING
    @Volatile private var phaseAt = 0L
    @Volatile private var lastSpeechAt = 0L
    @Volatile private var touchedAt = 0L
    private var pressAt = 0L
    private var pressStartedTalk = false
    private var volumeHeld = false
    private var conn: HttpURLConnection? = null
    private var focus: AudioFocusRequest? = null

    // the reply's text (main thread): where the conversation stood when the talking began, and what has been shown
    private var exchange = 0 // counts the talks, so an old poll lets go
    private var baseSession: String? = null
    private var baseTurns: Int? = null
    private var etag: String? = null
    private var shownReply: String? = null
    private var replyAt = 0L
    private var agentBusy = false
    private var polling = false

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
        talk(holding = false)
        main.post(tick)
    }

    /** The side button again while this is open: send now if listening, or talk again. */
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        if (phase == Phase.LISTENING) letGo() else if (!micOpen) { player.cut(); talk(holding = false) }
    }

    override fun onStop() {
        super.onStop()
        if (!isChangingConfigurations) finish() // put away or locked: the session ends, as the page's does
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        size() // folded or unfolded: the cover screen and the inner one differ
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
        web.destroy()
    }

    /** Any touch keeps the reply on screen a while longer. */
    override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
        touchedAt = SystemClock.elapsedRealtime()
        return super.dispatchTouchEvent(ev)
    }

    /** A volume key held while listening is the talk button: let go to send. Otherwise the keys set the volume. */
    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        val volume = event.keyCode == KeyEvent.KEYCODE_VOLUME_UP || event.keyCode == KeyEvent.KEYCODE_VOLUME_DOWN
        if (volume && event.action == KeyEvent.ACTION_DOWN && (phase == Phase.LISTENING || volumeHeld)) {
            if (event.repeatCount == 0 && !volumeHeld) {
                volumeHeld = true
                press()
            }
            return true
        }
        if (volume && event.action == KeyEvent.ACTION_UP && volumeHeld) {
            volumeHeld = false
            release()
            return true
        }
        return super.dispatchKeyEvent(event)
    }

    // ---- the screen ---------------------------------------------------------------------------------------------

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    @SuppressLint("SetJavaScriptEnabled", "ClickableViewAccessibility")
    private fun buildUi() {
        dark = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES
        val card = if (dark) 0xFF1E2128.toInt() else Color.WHITE // the web app's --card
        val accent = if (dark) 0xFF7AA2FF.toInt() else 0xFF2B5BD7.toInt() // its --accent, the user's bubble
        val ink = if (dark) 0xFFE7EAF0.toInt() else 0xFF1D2330.toInt()
        web = WebView(this).apply {
            setBackgroundColor(card)
            settings.javaScriptEnabled = true
            settings.allowFileAccess = false // (the app's own assets still load)
            settings.allowContentAccess = false
            settings.blockNetworkLoads = true // the page shows text: nothing it holds is fetched
            settings.setGeolocationEnabled(false)
            isVerticalScrollBarEnabled = true
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                    open(request.url)
                    return true // the page never goes anywhere: a link opens in its own app
                }

                override fun onPageFinished(view: WebView, url: String) {
                    pageReady = true
                    pending.forEach { web.evaluateJavascript(it, null) }
                    pending.clear()
                }
            }
            loadUrl("file:///android_asset/chat.html")
        }
        js("ui.theme(${q(if (dark) "dark" else "light")})")
        val close = Button(this, null, android.R.attr.borderlessButtonStyle).apply {
            text = "Close"
            setTextColor(ink)
            setOnClickListener { finish() }
        }
        talkButton = TextView(this).apply {
            gravity = Gravity.CENTER
            textSize = 17f
            setTextColor(Color.WHITE)
            minHeight = dp(56)
            setPadding(dp(12), dp(8), dp(12), dp(8))
            background = RippleDrawable(ColorStateList.valueOf(0x40FFFFFF),
                GradientDrawable().apply { setColor(accent); cornerRadius = dp(28).toFloat() }, null)
            isClickable = true
            setOnTouchListener { v, ev ->
                when (ev.actionMasked) {
                    MotionEvent.ACTION_DOWN -> { v.isPressed = true; press() }
                    MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> { v.isPressed = false; release() }
                }
                true
            }
        }
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(8), dp(4), dp(12), dp(12))
            addView(close, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT))
            addView(talkButton, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply { marginStart = dp(4) })
        }
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = GradientDrawable().apply { setColor(card); cornerRadius = dp(20).toFloat() }
            outlineProvider = ViewOutlineProvider.BACKGROUND
            clipToOutline = true
            addView(web, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
            addView(row, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        }
        setContentView(root)
        size()
        label()
    }

    /** Most of the screen it is on: the cover screen's narrow one, or a column of the inner one. */
    private fun size() {
        val m = resources.displayMetrics
        val w = minOf(m.widthPixels - dp(24), dp(620))
        val h = minOf((m.heightPixels * 0.78).toInt(), dp(900))
        window.setLayout(w, h)
    }

    private fun q(s: String): String = JSONObject.quote(s)

    /** A call into the page (chat.js's ui), in order, once it has loaded. */
    private fun js(code: String) = main.post {
        if (!alive) return@post
        if (pageReady) web.evaluateJavascript(code, null) else pending.add(code)
    }

    private fun status(text: String) = js("ui.status(${q(text)})")

    /** The talk button says what holding or tapping it does now. */
    private fun label() = main.post {
        if (!::talkButton.isInitialized) return@post
        talkButton.text = when {
            phase == Phase.LISTENING && held -> "Release to send"
            phase == Phase.LISTENING -> "Tap to send · hold to talk"
            else -> "Hold to talk"
        }
    }

    /** A link in the reply: in its own app, once the phone is unlocked. */
    private fun open(uri: Uri) {
        if (uri.scheme !in setOf("https", "http", "mailto", "tel", "geo")) return
        val go = { runCatching { startActivity(Intent(Intent.ACTION_VIEW, uri).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) } }
        val keyguard = getSystemService(KeyguardManager::class.java)
        if (!keyguard.isKeyguardLocked) {
            go()
            return
        }
        keyguard.requestDismissKeyguard(this, object : KeyguardManager.KeyguardDismissCallback() {
            override fun onDismissSucceeded() { go() }
        })
    }

    private fun setPhase(p: Phase) {
        phase = p
        phaseAt = SystemClock.elapsedRealtime()
        label()
    }

    /** The talk button (or a volume key) goes down: held while listening, or a new prompt held from the start. */
    private fun press() {
        if (micOpen && phase != Phase.LISTENING) return // the prompt just let go is still going out: this press is too soon
        pressAt = SystemClock.elapsedRealtime()
        pressStartedTalk = phase != Phase.LISTENING
        if (phase == Phase.LISTENING) {
            held = true
            label()
        } else {
            player.cut()
            talk(holding = true)
        }
    }

    /** It comes up: the prompt is sent at once. A tap that started a prompt leaves it listening hands-free instead. */
    private fun release() {
        val tap = SystemClock.elapsedRealtime() - pressAt < TAP_MS
        held = false
        if (phase != Phase.LISTENING) return
        if (tap && pressStartedTalk) label() else letGo()
    }

    /** The end of the prompt, at once: the mic stops (its last block goes), the recorder sends what's left and lets go
     *  of the button on Dispatch's side, which sends the prompt without waiting for a pause. */
    private fun letGo() {
        held = false
        recording = false
        setPhase(Phase.SENDING)
        status("Sending…")
    }

    /** Moves on when the exchange is over, or closes the screen when it has waited too long. */
    private val tick = object : Runnable {
        override fun run() {
            if (!alive) return
            val now = SystemClock.elapsedRealtime()
            when (phase) {
                Phase.SENDING -> if (now - phaseAt > SENDING_MS) done("Nothing was sent")
                Phase.WAITING -> when {
                    shownReply != null && !agentBusy && !player.playing && now - replyAt > UNSPOKEN_MS -> read()
                    now - phaseAt > REPLY_MS ->
                        if (shownReply != null) read() else done("No reply yet. A later one plays next time.")
                }
                Phase.SPEAKING -> if (!player.playing && now - lastSpeechAt > SPOKEN_MS) {
                    if (shownReply.isNullOrEmpty() && !agentBusy) finish() else read()
                }
                Phase.READING -> if (now - maxOf(phaseAt, touchedAt) > READ_MS) finish()
                else -> {}
            }
            main.postDelayed(this, 250)
        }
    }

    private fun read() {
        setPhase(Phase.READING)
        status("")
    }

    private fun done(why: String, linger: Long = 2500) {
        setPhase(Phase.DONE)
        status(why)
        js("ui.thinking(false)")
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

    // ---- the reply's text ---------------------------------------------------------------------------------------

    /** Where the conversation stands before this prompt, so its reply is told from the ones before. */
    private fun baseline() {
        val n = exchange
        baseSession = null
        baseTurns = null
        shownReply = null
        agentBusy = false
        Thread({
            val got = runCatching { dispatch.agent(null) }.getOrNull()
            val body = got?.third
            main.post {
                // (too late once the prompt may be in it: the last phone prompt is taken instead)
                if (n != exchange || phase != Phase.LISTENING || got?.first != 200 || body == null) return@post
                baseSession = body.optString("session")
                baseTurns = body.optJSONArray("turns")?.length()
            }
        }, "agent").start()
    }

    /** Reads the conversation every POLL_MS from the prompt's sending until its reply is complete. */
    private fun poll() {
        if (polling) return
        polling = true
        val n = exchange
        val started = SystemClock.elapsedRealtime()
        Thread({
            try {
                while (alive && n == exchange && SystemClock.elapsedRealtime() - started < 3 * REPLY_MS) {
                    val got = runCatching { dispatch.agent(etag) }.getOrNull()
                    if (got != null && got.first == 200 && got.third != null) {
                        etag = got.second
                        val body = got.third!!
                        val complete = java.util.concurrent.CountDownLatch(1)
                        var finished = false
                        main.post {
                            finished = showReply(n, body)
                            complete.countDown()
                        }
                        complete.await()
                        if (finished) break
                    }
                    Thread.sleep(POLL_MS)
                }
            } catch (_: InterruptedException) {
            } finally {
                main.post { if (n == exchange) polling = false }
            }
        }, "reply").start()
    }

    /** -> whether the reply is complete (the agent has stopped working with it there). */
    private fun showReply(n: Int, body: JSONObject): Boolean {
        if (n != exchange || !alive) return true
        val arr = body.optJSONArray("turns") ?: return false
        val turns = (0 until arr.length()).map { arr.getJSONObject(it).let { t -> Turn(t.optString("role"), t.optString("text"), t.optString("endpoint")) } }
        val from = if (baseTurns != null && body.optString("session") == baseSession) baseTurns else if (baseTurns != null) 0 else null
        val reply = Reply.find(turns, from)
        agentBusy = body.optBoolean("busy")
        if (reply.isNullOrEmpty()) {
            js("ui.thinking(true)")
            return false
        }
        if (reply != shownReply) {
            shownReply = reply
            replyAt = SystemClock.elapsedRealtime()
            js("ui.reply(${q(reply)})")
        }
        return !agentBusy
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
            "state" -> {
                val state = ev.optString("state")
                if (state == "off" && phase == Phase.LISTENING) {
                    status("Off: ${ev.optString("reason").ifEmpty { "voice input is off" }}")
                } else if (state == "idle" && phase == Phase.SENDING) {
                    main.postDelayed({ if (phase == Phase.SENDING) done("Nothing was sent") }, 1500)
                }
            }
            "transcript" -> if (phase == Phase.LISTENING || phase == Phase.SENDING) {
                val text = ev.optString("text")
                val partial = ev.optString("partial")
                if (text.isNotBlank() || partial.isNotBlank()) transcribedAt = SystemClock.elapsedRealtime()
                js("ui.user(${q(text)}, ${q(partial)})")
            }
            "submitted" -> main.post {
                setPhase(Phase.WAITING)
                js("ui.user(${q(ev.optString("text"))}, '')")
                status("")
                js("ui.thinking(true)")
                poll()
            }
            "refused", "error" -> status(ev.optString("message").ifEmpty { "Something went wrong" })
            "buzz" -> buzz()
            "audio" -> {
                val bytes = Base64.decode(ev.optString("pcm"), Base64.DEFAULT)
                val pcm = ShortArray(bytes.size / 2)
                ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().get(pcm)
                val sr = ev.optInt("sr", SPEECH_SR)
                player.play(sr, pcm)
                if (sr == SPEECH_SR && phase != Phase.LISTENING) {
                    lastSpeechAt = SystemClock.elapsedRealtime() + pcm.size * 1000L / sr
                    if (phase != Phase.SPEAKING) main.post {
                        setPhase(Phase.SPEAKING)
                        status("")
                        poll() // (a reply kept from an earlier session comes this way too)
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
        status("Listening…")
    }

    // ---- the microphone -----------------------------------------------------------------------------------------

    /** Records at once (before the session is there: those blocks are kept and sent when it is) until the button is let
     *  go, or talking hands-free, until the speech ends; then lets go of the talk button on Dispatch's side. */
    private fun talk(holding: Boolean) {
        exchange++
        polling = false
        etag = null
        held = holding
        setPhase(Phase.LISTENING)
        recording = true
        down = false
        transcribedAt = 0L
        js("ui.turn()")
        status("Listening…")
        baseline()
        buzz()
        if (sid != null) pushDown()
        micOpen = true
        Thread({ try { record() } finally { micOpen = false } }, "mic").start()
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
        var transcribed = 0L
        var wasHeld = held
        val began = SystemClock.elapsedRealtime()
        rec.startRecording()
        try {
            while (recording && alive) {
                val block = ShortArray(BLOCK)
                var n = 0
                while (n < BLOCK) {
                    val got = rec.read(block, n, BLOCK - n)
                    if (got <= 0) throw IOException("read $got")
                    n += got
                }
                transcribedAt.let { if (it != transcribed) { transcribed = it; listen.transcribed() } }
                verdict = listen.feed(Listen.dbfs(block))
                wasHeld = wasHeld || held
                // held: only letting go ends it. Hands-free (or held, then let go of with a tap): the pause does.
                if (held) {
                    if (SystemClock.elapsedRealtime() - began > HELD_MAX_MS) break
                    verdict = Listen.Verdict.GOING
                } else if (verdict != Listen.Verdict.GOING) {
                    break
                }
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
        // Nothing heard, by the level or by Dispatch, and nothing held: let go without sending. (A press of Send, or a
        // let-go hold, always sends: Dispatch decides what was said.)
        if (verdict == Listen.Verdict.NOTHING && !wasHeld && transcribed == 0L) {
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
        main.post {
            if (phase != Phase.LISTENING) return@post
            setPhase(Phase.SENDING)
            status("Sending…")
        }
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
