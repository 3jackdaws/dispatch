package local.dispatch.assistant

/** Which of the agent's replies answers what was just said: the notes agent's conversation (GET /api/agent) as
 *  (role, text) turns, and where it stood when the talking began. */
object Reply {
    const val TAG = "[from Phone]" // how Dispatch marks a prompt from the phone

    /** The reply's Markdown (the agent's messages after the first phone prompt from `from` on, until the next prompt), ""
     *  when the prompt is there but nothing answers it yet, or null when the prompt isn't there yet. With no `from` (the
     *  conversation couldn't be read when the talking began), the last phone prompt is taken. */
    fun find(turns: List<Pair<String, String>>, from: Int?): String? {
        val start = if (from != null && from <= turns.size) from else 0
        val prompt = if (from != null && from <= turns.size) {
            (start until turns.size).firstOrNull { isPhone(turns[it]) }
        } else {
            turns.indices.lastOrNull { isPhone(turns[it]) }
        } ?: return null
        val out = ArrayList<String>()
        for (i in prompt + 1 until turns.size) {
            val (role, text) = turns[i]
            if (role == "user") break
            if (role == "assistant" && text.isNotBlank()) out.add(text.trim())
        }
        return out.joinToString("\n\n")
    }

    private fun isPhone(turn: Pair<String, String>) = turn.first == "user" && turn.second.trimStart().startsWith(TAG)
}
