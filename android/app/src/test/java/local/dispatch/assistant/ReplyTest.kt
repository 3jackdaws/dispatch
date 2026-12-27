package local.dispatch.assistant

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ReplyTest {
    private infix fun String.to(text: String) = Turn(this, text)
    private fun phone(text: String) = Turn("user", text, "Phone") // a prompt with the hook context

    private val before = listOf(
        "user" to "[from Phone] How many cats do I have?",
        "assistant" to "Two, by your notes.",
    )

    @Test
    fun theReplyAfterThePromptFromWhereTheTalkingBegan() {
        val turns = before + listOf(
            phone("Show me a table"),
            "assistant" to "| a | b |\n|---|---|\n| 1 | 2 |",
            "assistant" to "Done.",
            "user" to "typed at the Mac",
            "assistant" to "not this one",
        )
        assertEquals("| a | b |\n|---|---|\n| 1 | 2 |\n\nDone.", Reply.find(turns, before.size))
    }

    @Test
    fun notThereYetOrNotAnsweredYet() {
        assertNull(Reply.find(before, before.size)) // the prompt isn't in the conversation yet
        assertEquals("", Reply.find(before + listOf("user" to "[from Phone] hello"), before.size)) // nothing answers it yet
    }

    @Test
    fun anEarlierReplyIsNeverTakenForThisOne() {
        val turns = before + listOf("user" to "typed at the Mac", "assistant" to "an answer to that")
        assertNull(Reply.find(turns, before.size))
    }

    @Test
    fun withoutWhereItBeganTheLastPhonePrompt() {
        val turns = before + listOf(phone("And dogs?"), "assistant" to "None.")
        assertEquals("None.", Reply.find(turns, null))
        assertEquals("None.", Reply.find(turns, turns.size + 3)) // a new, shorter session
    }
}
