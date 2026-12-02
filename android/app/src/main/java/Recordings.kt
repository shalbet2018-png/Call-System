package ke.callsystem

import android.Manifest
import android.content.ContentUris
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.MediaStore
import kotlin.math.abs

/**
 * Finds the audio file the phone's built-in call recorder saved for a call.
 * Android doesn't let ordinary apps record calls, but Tecno/Infinix/itel, Samsung, Xiaomi, Oppo etc.
 * have their own recorder that saves files we can read and upload.
 */
object Recordings {
    data class Found(val mediaId: String, val uri: Uri, val name: String, val size: Long, val mime: String?)

    private val CALL_WORDS = listOf("call", "record", "rec_", "voicecall", "phonerecord")
    private val SKIP_WORDS = listOf("whatsapp", "telegram", "voice notes", "voicenotes", "ringtone", "notification")

    val permission: String
        get() = if (Build.VERSION.SDK_INT >= 33) Manifest.permission.READ_MEDIA_AUDIO
        else Manifest.permission.READ_EXTERNAL_STORAGE

    fun hasPermission(ctx: Context) = ctx.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED

    /**
     * Best matching recording for a call that started at [startMs] and lasted [durationSec].
     * The file must be created around the call's start and finished soon after it ends,
     * and files already given to another call ([used]) are skipped.
     */
    fun find(ctx: Context, number: String, startMs: Long, durationSec: Long, used: Set<String>): Found? {
        if (!hasPermission(ctx)) return null
        val startS = startMs / 1000
        val endS = startS + durationSec
        val from = startS - 15
        val to = endS + 180
        val pathCol = if (Build.VERSION.SDK_INT >= 29) MediaStore.MediaColumns.RELATIVE_PATH
        else @Suppress("DEPRECATION") MediaStore.MediaColumns.DATA
        val proj = arrayOf(
            MediaStore.MediaColumns._ID, MediaStore.MediaColumns.DISPLAY_NAME, MediaStore.MediaColumns.DATE_ADDED,
            MediaStore.MediaColumns.DATE_MODIFIED, MediaStore.MediaColumns.SIZE, MediaStore.MediaColumns.MIME_TYPE, pathCol
        )
        val sel = "(${MediaStore.MediaColumns.DATE_ADDED} BETWEEN ? AND ?) OR (${MediaStore.MediaColumns.DATE_MODIFIED} BETWEEN ? AND ?)"
        val args = arrayOf(from.toString(), to.toString(), from.toString(), to.toString())
        val digits = number.filter { it.isDigit() }.takeLast(9)
        val nowS = System.currentTimeMillis() / 1000

        var best: Found? = null
        var bestScore = Long.MAX_VALUE
        ctx.contentResolver.query(MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, proj, sel, args, null)?.use { c ->
            while (c.moveToNext()) {
                val mediaId = c.getLong(0).toString()
                if (mediaId in used) continue
                val name = c.getString(1).orEmpty()
                val added = c.getLong(2)
                val modified = c.getLong(3)
                val size = c.getLong(4)
                // started during this call (not minutes later) and finished by shortly after it
                if (added !in from..to || modified < startS || modified > to) continue
                val where = (c.getString(6).orEmpty() + "/" + name).lowercase()
                if (size <= 0 || nowS - modified < 5) continue          // empty, or still being written
                if (SKIP_WORDS.any { it in where }) continue
                val hasNumber = digits.length >= 7 && name.filter { it.isDigit() }.contains(digits)
                val looksLikeCall = CALL_WORDS.any { it in where }
                if (!hasNumber && !looksLikeCall) continue
                // closest to when the call ended (when recorders finish the file); number in name wins
                val score = (if (hasNumber) 0L else 100_000L) + minOf(abs(added - endS), abs(modified - endS))
                if (score < bestScore) {
                    bestScore = score
                    best = Found(
                        mediaId,
                        ContentUris.withAppendedId(MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, c.getLong(0)),
                        name, size, c.getString(5)
                    )
                }
            }
        }
        return best
    }

    fun extension(f: Found): String {
        val fromName = f.name.substringAfterLast('.', "").lowercase()
        if (fromName.length in 2..5 && fromName.all { it.isLetterOrDigit() }) return fromName
        return when (f.mime) {
            "audio/mp4", "audio/m4a", "audio/x-m4a" -> "m4a"
            "audio/mpeg" -> "mp3"
            "audio/amr" -> "amr"
            "audio/3gpp" -> "3gp"
            "audio/ogg" -> "ogg"
            "audio/wav", "audio/x-wav" -> "wav"
            else -> "m4a"
        }
    }
}
