package local.dispatch.assistant

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.app.role.RoleManager
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import java.io.IOException

/** The app's own screen: the companion site's link (its address and token), the microphone permission, the way to make this
 *  the digital assistant, and a try. */
class SetupActivity : Activity() {
    private lateinit var siteView: TextView
    private lateinit var micView: TextView
    private lateinit var roleView: TextView
    private lateinit var linkBox: EditText

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val pad = (16 * resources.displayMetrics.density).toInt()
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
        }
        fun text(s: String, size: Float = 15f) = TextView(this).apply {
            text = s
            textSize = size
            setPadding(0, pad / 2, 0, pad / 4)
        }.also { col.addView(it) }
        fun button(s: String, onClick: () -> Unit) = Button(this).apply {
            text = s
            setOnClickListener { onClick() }
        }.also { col.addView(it) }

        text("Dispatch assistant", 24f)
        text("Hold the side button and talk: Dispatch hears it on the Phone endpoint. To send the moment you're done, hold " +
            "the screen's talk button (or a volume key) while you talk and let go; hands-free, a pause sends it. The " +
            "reply is spoken and shown here.")

        text("1. The companion site", 18f)
        siteView = text("")
        linkBox = EditText(this).apply {
            hint = "https://…/?token=…"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            isSingleLine = true
        }
        col.addView(linkBox)
        text("Scan the Phone setup code (Dispatch's web page on the Mac, Settings, Companion and phone), or paste the companion site's link " +
            "(the one with ?token=).")
        button("Scan the setup code") { scan() }
        button("Paste and save") {
            val clip = getSystemService(ClipboardManager::class.java).primaryClip
            val pasted = clip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this)?.toString().orEmpty()
            if (pasted.isNotBlank()) linkBox.setText(pasted)
            save()
        }
        button("Save") { save() }
        button("Forget this site") {
            Site.forget(this)
            refresh()
        }

        text("2. The microphone", 18f)
        micView = text("")
        button("Allow the microphone") { requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 1) }

        text("3. The side button", 18f)
        roleView = text("")
        button("Choose the digital assistant app") { openAssistantSettings() }
        text("Choose Dispatch under Digital assistant app. Then Settings > Advanced features > Side button > " +
            "Press and hold > Digital assistant.")

        text("4. Try it", 18f)
        button("Talk to Dispatch") { startActivity(Intent(this, ListenActivity::class.java)) }

        setContentView(ScrollView(this).apply { addView(col) })
    }

    override fun onResume() {
        super.onResume()
        refresh()
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        refresh()
    }

    private fun refresh() {
        val site = Site.load(this)
        siteView.text = site?.let { "Set: ${it.base} (token saved)" } ?: "Not set yet."
        val mic = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
        micView.text = if (mic) "Allowed." else "Not allowed yet."
        val role = getSystemService(RoleManager::class.java)
        roleView.text = if (role.isRoleHeld(RoleManager.ROLE_ASSISTANT)) "Dispatch is the digital assistant."
        else "Dispatch is not the digital assistant yet."
    }

    /** Google's code scanner (Play services): its own camera screen, so this app needs no camera permission. */
    private fun scan() {
        val options = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).build()
        GmsBarcodeScanning.getClient(this, options).startScan()
            .addOnSuccessListener { code -> save(code.rawValue.orEmpty()) }
            .addOnFailureListener { e -> siteView.text = "The scanner didn't work: ${e.message}. Paste the link instead." }
    }

    private fun save(link: String = linkBox.text.toString()) {
        val site = Site.parse(link)
        if (site == null) {
            siteView.text = "That isn't the companion site's link (https://…/?token=…)."
            return
        }
        val current = Site.load(this)
        if (current != null) {
            if (current.allows(site)) store(site)
            else siteView.text = "That link is for ${site.base}, but this phone is set to ${current.base}. Forget this site first to change it."
            return
        }
        if (isFinishing) return
        AlertDialog.Builder(this)
            .setTitle("Use this site?")
            .setMessage("${site.base}\n\nWhat you say to Dispatch on this phone will be sent there. Continue only if this is your own companion site.")
            .setPositiveButton("Use it") { _, _ -> store(site) }
            .setNegativeButton("Cancel", null)
            .show()
    }

    /** Keeps the site, and asks it whether it works. */
    private fun store(site: Site) {
        Site.save(this, site)
        linkBox.setText("")
        siteView.text = "Saved ${site.base}. Checking…"
        Thread {
            val result = try {
                val (code, body) = Dispatch(site).status()
                when {
                    code == 401 -> "Saved, but the site refused the token."
                    code != 200 -> "Saved, but the site said HTTP $code."
                    body.optJSONObject("service")?.optBoolean("answering") != true -> "Saved. The site works, but Dispatch isn't answering."
                    else -> {
                        val eps = body.optJSONArray("endpoints")
                        val phone = (0 until (eps?.length() ?: 0)).map { eps!!.getJSONObject(it) }.firstOrNull { it.optString("id") == "phone" }
                        when {
                            phone == null -> "Saved. Dispatch answers, but it has no Phone endpoint."
                            !phone.optBoolean("enabled") -> "Saved. Dispatch answers, but the Phone endpoint is muted."
                            else -> "Saved. Dispatch answers, and the Phone endpoint is on."
                        }
                    }
                }
            } catch (e: IOException) {
                "Saved, but the site can't be reached: ${e.message}"
            }
            runOnUiThread { siteView.text = "${site.base}\n$result" }
        }.start()
    }

    private fun openAssistantSettings() {
        for (action in listOf(Settings.ACTION_MANAGE_DEFAULT_APPS_SETTINGS, Settings.ACTION_VOICE_INPUT_SETTINGS, Settings.ACTION_SETTINGS)) {
            try {
                startActivity(Intent(action))
                return
            } catch (_: Exception) {
            }
        }
    }
}
