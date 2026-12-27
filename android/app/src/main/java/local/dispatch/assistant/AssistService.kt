package local.dispatch.assistant

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.service.voice.VoiceInteractionService
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService

/** The default digital assistant (Settings > Apps > Default apps > Digital assistant app). The side button's press and
 *  hold (Settings > Advanced features > Side button) shows a session, even on the lock screen, and the session opens
 *  ListenActivity, which shows over the lock screen. */
class AssistService : VoiceInteractionService()

class AssistSessionService : VoiceInteractionSessionService() {
    override fun onNewSession(args: Bundle?): VoiceInteractionSession = AssistSession(this)
}

class AssistSession(context: Context) : VoiceInteractionSession(context) {
    override fun onShow(args: Bundle?, showFlags: Int) {
        super.onShow(args, showFlags)
        startAssistantActivity(Intent(context, ListenActivity::class.java))
        hide() // the session has no window of its own: ListenActivity is the screen
    }
}
