package ke.callsystem

import android.Manifest
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.provider.CallLog
import android.telephony.SubscriptionManager
import android.telephony.TelephonyManager
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.util.UUID
import java.util.concurrent.TimeUnit

/** Saved settings. */
object Prefs {
    fun of(ctx: Context): SharedPreferences = ctx.getSharedPreferences("callsystem", Context.MODE_PRIVATE)

    fun deviceId(ctx: Context): String {
        val p = of(ctx)
        return p.getString("device", null) ?: UUID.randomUUID().toString().take(8).also {
            p.edit().putString("device", it).apply()
        }
    }

    /** "http://192.168.1.5:8080/" or "192.168.1.5:8080" -> "http://192.168.1.5:8080" */
    fun cleanUrl(raw: String): String {
        var u = raw.trim().trimEnd('/')
        if (u.isNotEmpty() && !u.startsWith("http://") && !u.startsWith("https://")) u = "http://$u"
        return u
    }
}

data class Sim(val accountId: String, val label: String)

object CallSync {
    private const val OVERLAP_MS = 60 * 60 * 1000L  // re-send the last hour each time (server ignores repeats)
    private const val BATCH = 200

    fun hasPermission(ctx: Context) =
        ctx.checkSelfPermission(Manifest.permission.READ_CALL_LOG) == PackageManager.PERMISSION_GRANTED

    /** SIM lines seen in the call log, labelled with carrier name where Android tells us. */
    fun sims(ctx: Context): List<Sim> {
        if (!hasPermission(ctx)) return emptyList()
        val ids = linkedSetOf<String>()
        ctx.contentResolver.query(
            CallLog.Calls.CONTENT_URI, arrayOf(CallLog.Calls.PHONE_ACCOUNT_ID),
            null, null, "${CallLog.Calls.DATE} DESC"
        )?.use { c -> while (c.moveToNext() && ids.size < 10) c.getString(0)?.let { if (it.isNotBlank()) ids.add(it) } }

        val subs = try {
            if (ctx.checkSelfPermission(Manifest.permission.READ_PHONE_STATE) == PackageManager.PERMISSION_GRANTED)
                ctx.getSystemService(SubscriptionManager::class.java)?.activeSubscriptionInfoList.orEmpty()
            else emptyList()
        } catch (e: SecurityException) { emptyList() }

        return ids.map { id ->
            val sub = subs.firstOrNull { s ->
                val icc = runCatching { s.iccId }.getOrNull()  // hidden on newer Android
                id == s.subscriptionId.toString() || (!icc.isNullOrEmpty() && id.startsWith(icc))
            }
            if (sub != null) Sim(id, "SIM ${sub.simSlotIndex + 1} · ${sub.carrierName ?: sub.displayName}")
            else Sim(id, "Line …${id.takeLast(6)}")
        }
    }

    /** Sends new call-log entries to the server. Returns a short status message. Throws IOException on network errors. */
    fun run(ctx: Context): String {
        val p = Prefs.of(ctx)
        val base = p.getString("url", "").orEmpty()
        val key = p.getString("key", "").orEmpty()
        if (base.isEmpty() || key.isEmpty()) return "Not set up yet"
        if (!hasPermission(ctx)) return "Call log permission missing"

        val sim = p.getString("sim", "").orEmpty()
        val startFrom = p.getLong("since", 0L)
        val lastSynced = p.getLong("last_synced", 0L)
        val from = maxOf(startFrom, lastSynced - OVERLAP_MS)

        val entries = mutableListOf<JSONObject>()
        var newest = lastSynced
        ctx.contentResolver.query(
            CallLog.Calls.CONTENT_URI,
            arrayOf(CallLog.Calls._ID, CallLog.Calls.NUMBER, CallLog.Calls.CACHED_NAME, CallLog.Calls.TYPE,
                CallLog.Calls.DURATION, CallLog.Calls.DATE, CallLog.Calls.PHONE_ACCOUNT_ID),
            "${CallLog.Calls.DATE} > ?", arrayOf(from.toString()), "${CallLog.Calls.DATE} ASC"
        )?.use { c ->
            while (c.moveToNext()) {
                val account = c.getString(6).orEmpty()
                if (sim.isNotEmpty() && account != sim) continue
                val date = c.getLong(5)
                entries.add(JSONObject().apply {
                    put("id", c.getLong(0))
                    put("number", c.getString(1).orEmpty())
                    put("name", c.getString(2).orEmpty())
                    put("type", c.getInt(3))
                    put("duration", c.getLong(4))
                    put("date", date)
                })
                if (date > newest) newest = date
            }
        }

        var sent = 0
        for (chunk in entries.chunked(BATCH)) {
            val body = JSONObject()
                .put("device", Prefs.deviceId(ctx))
                .put("staff", p.getString("staff", "").orEmpty())
                .put("calls", JSONArray(chunk))
            post("$base/webhook/android?key=${URLEncoder.encode(key, "UTF-8")}", body.toString())
            sent += chunk.size
        }
        p.edit().putLong("last_synced", newest).apply()

        val recs = uploadRecordings(ctx, base, key)
        var msg = if (sent == 0) "Up to date" else "Sent $sent call(s)"
        if (recs > 0) msg += " · 🎙 $recs recording(s)"
        p.edit()
            .putLong("last_ok", System.currentTimeMillis())
            .putString("last_result", msg)
            .apply()
        return msg
    }

    /** Uploads the built-in recorder's file for each answered call of the last 2 days not yet uploaded. */
    fun uploadRecordings(ctx: Context, base: String, key: String): Int {
        val p = Prefs.of(ctx)
        if (!p.getBoolean("upload_rec", true) || !Recordings.hasPermission(ctx)) return 0
        val done = HashSet(p.getStringSet("rec_done", emptySet()).orEmpty())
        val usedFiles = HashSet(p.getStringSet("rec_files", emptySet()).orEmpty())  // one file, one call
        val sim = p.getString("sim", "").orEmpty()
        val from = maxOf(p.getLong("since", 0L), System.currentTimeMillis() - 48 * 3600 * 1000L)
        var uploaded = 0
        ctx.contentResolver.query(
            CallLog.Calls.CONTENT_URI,
            arrayOf(CallLog.Calls._ID, CallLog.Calls.NUMBER, CallLog.Calls.DATE, CallLog.Calls.DURATION,
                CallLog.Calls.PHONE_ACCOUNT_ID),
            "${CallLog.Calls.DATE} > ? AND ${CallLog.Calls.DURATION} > 0", arrayOf(from.toString()),
            "${CallLog.Calls.DATE} DESC"
        )?.use { c ->
            while (c.moveToNext()) {
                val id = c.getLong(0).toString()
                if (id in done) continue
                if (sim.isNotEmpty() && c.getString(4).orEmpty() != sim) continue
                val rec = Recordings.find(ctx, c.getString(1).orEmpty(), c.getLong(2), c.getLong(3), usedFiles)
                    ?: continue
                val url = "$base/webhook/recording?key=${URLEncoder.encode(key, "UTF-8")}" +
                    "&device=${Prefs.deviceId(ctx)}&id=$id&ext=${Recordings.extension(rec)}"
                try {
                    upload(ctx, url, rec)
                    done.add(id)
                    usedFiles.add(rec.mediaId)
                    uploaded++
                } catch (e: HttpError) {
                    when (e.code) {
                        404 -> {}                               // server hasn't got this call yet: next time
                        409 -> usedFiles.add(rec.mediaId)       // file already belongs to another call
                        else -> throw e
                    }
                }
            }
        }
        // keep the remembered list small: newest 500 call ids
        val trimmed = done.sortedByDescending { it.toLongOrNull() ?: 0L }.take(500).toSet()
        val trimmedFiles = usedFiles.sortedByDescending { it.toLongOrNull() ?: 0L }.take(500).toSet()
        p.edit()
            .putStringSet("rec_done", HashSet(trimmed))
            .putStringSet("rec_files", HashSet(trimmedFiles))
            .apply()
        return uploaded
    }

    private fun upload(ctx: Context, url: String, rec: Recordings.Found) {
        val conn = URL(url).openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "POST"
            conn.connectTimeout = 10_000
            conn.readTimeout = 120_000
            conn.doOutput = true
            conn.setFixedLengthStreamingMode(rec.size)
            conn.setRequestProperty("Content-Type", rec.mime ?: "application/octet-stream")
            ctx.contentResolver.openInputStream(rec.uri)?.use { input ->
                conn.outputStream.use { input.copyTo(it, 64 * 1024) }
            } ?: throw IOException("can't open ${rec.name}")
            val code = conn.responseCode
            if (code !in 200..299) throw HttpError(code)
            conn.inputStream.use { it.readBytes() }
        } finally {
            conn.disconnect()
        }
    }

    /** Checks the address and key. */
    fun ping(base: String, key: String): String = try {
        post("$base/webhook/ping?key=${URLEncoder.encode(key, "UTF-8")}", "")
        "Connected ✓"
    } catch (e: HttpError) {
        if (e.code == 403) "Server found, but the sync key is wrong" else "Server error ${e.code}"
    } catch (e: IOException) {
        "Can't reach the server: ${e.message ?: e.javaClass.simpleName}"
    }

    class HttpError(val code: Int) : IOException("HTTP $code")

    private fun post(url: String, json: String) {
        val conn = URL(url).openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "POST"
            conn.connectTimeout = 10_000
            conn.readTimeout = 30_000
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json")
            conn.outputStream.use { it.write(json.toByteArray()) }
            val code = conn.responseCode
            if (code !in 200..299) throw HttpError(code)
            conn.inputStream.use { it.readBytes() }
        } finally {
            conn.disconnect()
        }
    }

    // ---------------- scheduling ----------------
    private val net = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

    /** Background sync every 15 minutes (Android's minimum), whenever there is internet. */
    fun schedulePeriodic(ctx: Context) {
        val req = PeriodicWorkRequestBuilder<SyncWorker>(15, TimeUnit.MINUTES)
            .setConstraints(net)
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 1, TimeUnit.MINUTES)
            .build()
        WorkManager.getInstance(ctx).enqueueUniquePeriodicWork("periodic-sync", ExistingPeriodicWorkPolicy.KEEP, req)
    }

    /** Sync shortly after a call ends (the call log is written a moment after hang-up). */
    fun syncSoon(ctx: Context, delaySeconds: Long = 8) {
        val req = OneTimeWorkRequestBuilder<SyncWorker>()
            .setConstraints(net)
            .setInitialDelay(delaySeconds, TimeUnit.SECONDS)
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 1, TimeUnit.MINUTES)
            .build()
        WorkManager.getInstance(ctx).enqueueUniqueWork("sync-now", ExistingWorkPolicy.REPLACE, req)
        // second pass a bit later: some recorders finish saving the audio file after a delay
        val later = OneTimeWorkRequestBuilder<SyncWorker>()
            .setConstraints(net)
            .setInitialDelay(90, TimeUnit.SECONDS)
            .build()
        WorkManager.getInstance(ctx).enqueueUniqueWork("sync-later", ExistingWorkPolicy.REPLACE, later)
    }
}

class SyncWorker(ctx: Context, params: WorkerParameters) : Worker(ctx, params) {
    override fun doWork(): Result = try {
        CallSync.run(applicationContext)
        Result.success()
    } catch (e: IOException) {
        Prefs.of(applicationContext).edit().putString("last_result", "Waiting for connection: ${e.message}").apply()
        Result.retry()
    } catch (e: Exception) {
        Prefs.of(applicationContext).edit().putString("last_result", "Error: ${e.message}").apply()
        Result.failure()
    }
}

/** Fires on every call state change; when the phone goes back to idle a call just ended. */
class CallReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        if (intent.getStringExtra(TelephonyManager.EXTRA_STATE) == TelephonyManager.EXTRA_STATE_IDLE) {
            CallSync.syncSoon(ctx)
        }
    }
}
