package local.dispatch.assistant

import android.content.ComponentName
import android.content.Intent
import android.os.Bundle
import android.speech.RecognitionListener
import android.speech.RecognitionService
import android.speech.SpeechRecognizer

/** An assistant has to name a speech recognition service, and choosing the assistant makes it the phone's default one.
 *  Dispatch does its own recognition, so this one passes other apps' requests on to the recognizer that was there
 *  (Google's, when it's installed), so they keep working. */
class RelayRecognitionService : RecognitionService() {
    private var inner: SpeechRecognizer? = null

    override fun onStartListening(intent: Intent, listener: Callback) {
        inner?.destroy()
        val target = other()
        if (target == null) {
            listener.error(SpeechRecognizer.ERROR_CLIENT)
            return
        }
        inner = SpeechRecognizer.createSpeechRecognizer(this, target).apply {
            setRecognitionListener(Relay(listener))
            startListening(intent)
        }
    }

    override fun onStopListening(listener: Callback) {
        inner?.stopListening()
    }

    override fun onCancel(listener: Callback) {
        inner?.cancel()
    }

    override fun onDestroy() {
        inner?.destroy()
        inner = null
        super.onDestroy()
    }

    /** Another installed recognition service, Google's first. */
    private fun other(): ComponentName? {
        val found = packageManager.queryIntentServices(Intent(SERVICE_INTERFACE), 0)
            .map { ComponentName(it.serviceInfo.packageName, it.serviceInfo.name) }
            .filter { it.packageName != packageName }
        return found.firstOrNull { it.packageName.startsWith("com.google.") } ?: found.firstOrNull()
    }

    private class Relay(private val to: Callback) : RecognitionListener {
        override fun onReadyForSpeech(params: Bundle?) = to.readyForSpeech(params ?: Bundle())
        override fun onBeginningOfSpeech() = to.beginningOfSpeech()
        override fun onRmsChanged(rmsdB: Float) = to.rmsChanged(rmsdB)
        override fun onBufferReceived(buffer: ByteArray?) = to.bufferReceived(buffer ?: ByteArray(0))
        override fun onEndOfSpeech() = to.endOfSpeech()
        override fun onError(error: Int) = to.error(error)
        override fun onResults(results: Bundle?) = to.results(results ?: Bundle())
        override fun onPartialResults(partialResults: Bundle?) = to.partialResults(partialResults ?: Bundle())
        override fun onEvent(eventType: Int, params: Bundle?) {}
    }
}
