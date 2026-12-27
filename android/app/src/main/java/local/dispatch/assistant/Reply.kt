package local.dispatch.assistant

/** One turn of the notes agent's conversation (GET /api/agent): its role, text, and for a prompt Dispatch sent, the
 *  endpoint it came from (an older prompt has it as a [from <endpoint>] tag in its text instead). */
data class Turn(val role: String, val text: String, val endpoint: String = "")

/** Which of the agent's replies answers what was just said: the notes agent's conversation as turns, and where it stood
 *  when the talking began. */
object Reply {
    const val ENDPOINT = "Phone" // the endpoint Dispatch sends the phone's prompts from
    private const val TAG = "[from $ENDPOINT]" // how older prompts were marked

    /** The reply's Markdown (the agent's messages after the first phone prompt from `from` on, until the next prompt), ""
     *  when the prompt is there but nothing answers it yet, or null when the prompt isn't there yet. With no `from` (the
     *  conversation couldn't be read when the talking began), the last phone prompt is taken. */
    fun find(turns: List<Turn>, from: Int?): String? {
        val start = if (from != null && from <= turns.size) from else 0
        val prompt = if (from != null && from <= turns.size) {
            (start until turns.size).firstOrNull { isPhone(turns[it]) }
        } else {
            turns.indices.lastOrNull { isPhone(turns[it]) }
        } ?: return null
        val out = ArrayList<String>()
        for (i in prompt + 1 until turns.size) {
            val t = turns[i]
            if (t.role == "user") break
            if (t.role == "assistant" && t.text.isNotBlank()) out.add(t.text.trim())
        }
        return out.joinToString("\n\n")
    }

    private fun isPhone(t: Turn) = t.role == "user" && (t.endpoint == ENDPOINT || t.text.trimStart().startsWith(TAG))
}
