package ke.callsystem

import android.Manifest
import android.app.Activity
import android.app.DatePickerDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.provider.CallLog
import android.provider.Settings
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale

/** One-screen app: settings, status, and the latest calls with their sync state. */
class MainActivity : Activity() {
    private val green = Color.rgb(15, 138, 75)
    private val muted = Color.rgb(107, 117, 112)
    private val df = SimpleDateFormat("EEE d MMM, HH:mm", Locale.getDefault())
    private val dayFmt = SimpleDateFormat("d MMM yyyy", Locale.getDefault())

    private lateinit var status: TextView
    private lateinit var url: EditText
    private lateinit var key: EditText
    private lateinit var staff: EditText
    private lateinit var simSpinner: Spinner
    private lateinit var sinceBtn: Button
    private lateinit var recent: LinearLayout
    private lateinit var uploadRec: CheckBox
    private lateinit var scroll: ScrollView
    private var sims: List<Sim> = emptyList()
    private var since = 0L

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        title = "Call System"
        val p = Prefs.of(this)
        since = p.getLong("since", 0L)

        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(dp(18), dp(14), dp(18), dp(28)) }
        status = TextView(this).apply {
            textSize = 15f; setTextColor(Color.WHITE); setBackgroundColor(green)
            setPadding(dp(14), dp(12), dp(14), dp(12))
        }
        root.addView(status)

        root.addView(heading("Connection"))
        url = field(root, "Server address (shown in the desktop app under 📱 Connect phone)", p.getString("url", ""), InputType.TYPE_TEXT_VARIATION_URI)
        key = field(root, "Sync key", p.getString("key", ""), InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD)
        staff = field(root, "Who uses this phone (e.g. Reception)", p.getString("staff", ""), InputType.TYPE_TEXT_FLAG_CAP_WORDS)

        root.addView(label("Which SIM is the business (Safaricom) line?"))
        simSpinner = Spinner(this)
        root.addView(simSpinner)

        root.addView(label("Send calls starting from"))
        sinceBtn = Button(this).apply { setOnClickListener { pickDate() } }
        root.addView(sinceBtn)
        updateSinceText()

        uploadRec = CheckBox(this).apply {
            text = "Upload call recordings (turn on auto-record in your phone's dialer settings)"
            isChecked = p.getBoolean("upload_rec", true)
            setPadding(0, dp(10), 0, 0)
        }
        root.addView(uploadRec)

        root.addView(row(
            button("Save & test", primary = true) { save(); test() },
            button("Sync now") { save(); syncNow() },
        ))
        root.addView(button("Stop battery saver from pausing sync") {
            startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
        }.apply { layoutParams = LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(4) } })

        root.addView(heading("Latest calls on this phone"))
        recent = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        root.addView(recent)

        scroll = ScrollView(this).apply { addView(root) }
        setContentView(scroll)
        askPermissions()
        CallSync.schedulePeriodic(this)
    }

    override fun onResume() {
        super.onResume()
        refresh()
    }

    private fun askPermissions() {
        val need = arrayOf(Manifest.permission.READ_CALL_LOG, Manifest.permission.READ_PHONE_STATE, Recordings.permission)
            .filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (need.isNotEmpty()) requestPermissions(need.toTypedArray(), 1)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        refresh()
    }

    private fun refresh() {
        val p = Prefs.of(this)
        // SIM picker
        sims = CallSync.sims(this)
        val labels = listOf("All SIMs") + sims.map { it.label }
        simSpinner.adapter = ArrayAdapter(this, android.R.layout.simple_spinner_dropdown_item, labels)
        val chosen = p.getString("sim", "").orEmpty()
        simSpinner.setSelection(sims.indexOfFirst { it.accountId == chosen } + 1)

        // status banner
        status.text = when {
            !CallSync.hasPermission(this) -> "⚠ Allow access to call history so calls can be recorded"
            p.getString("url", "").isNullOrEmpty() -> "Enter the server address and sync key below"
            else -> {
                val ok = p.getLong("last_ok", 0L)
                "✓ ${p.getString("last_result", "Waiting for first sync")}" +
                    (if (ok > 0) "\nLast successful sync: ${df.format(Date(ok))}" else "") +
                    (if (uploadRec.isChecked && !Recordings.hasPermission(this))
                        "\n⚠ Allow access to audio files so recordings can be uploaded" else "")
            }
        }
        status.setBackgroundColor(if (CallSync.hasPermission(this) && !p.getString("url", "").isNullOrEmpty()) green else Color.rgb(183, 121, 31))
        showRecent()
    }

    private fun showRecent() {
        recent.removeAllViews()
        if (!CallSync.hasPermission(this)) return
        val p = Prefs.of(this)
        val lastSynced = p.getLong("last_synced", 0L)
        val sim = p.getString("sim", "").orEmpty()
        val recDone = p.getStringSet("rec_done", emptySet()).orEmpty()
        contentResolver.query(
            CallLog.Calls.CONTENT_URI,
            arrayOf(CallLog.Calls.NUMBER, CallLog.Calls.CACHED_NAME, CallLog.Calls.TYPE, CallLog.Calls.DURATION,
                CallLog.Calls.DATE, CallLog.Calls.PHONE_ACCOUNT_ID, CallLog.Calls._ID),
            null, null, "${CallLog.Calls.DATE} DESC"
        )?.use { c ->
            var shown = 0
            while (c.moveToNext() && shown < 25) {
                if (sim.isNotEmpty() && c.getString(5).orEmpty() != sim) continue
                val type = c.getInt(2)
                val dur = c.getLong(3)
                val date = c.getLong(4)
                val icon = when (type) { 2 -> "↗"; 3 -> "✕"; 5, 6 -> "⊘"; else -> "↙" }
                val who = c.getString(1).takeUnless { it.isNullOrBlank() } ?: c.getString(0).orEmpty()
                val synced = when {
                    date < since -> "not sent (before start date)"
                    date <= lastSynced -> "✓ synced"
                    else -> "waiting to sync"
                } + if (c.getLong(6).toString() in recDone) " · 🎙 recording sent" else ""
                recent.addView(TextView(this).apply {
                    text = "$icon  $who\n     ${df.format(Date(date))} · ${if (dur > 0) "${dur / 60}m ${dur % 60}s" else "no answer"} · $synced"
                    textSize = 14f
                    setPadding(0, dp(8), 0, dp(8))
                })
                shown++
            }
            if (shown == 0) recent.addView(label("No calls yet"))
        }
    }

    private fun save() {
        val sel = simSpinner.selectedItemPosition
        Prefs.of(this).edit()
            .putString("url", Prefs.cleanUrl(url.text.toString()))
            .putString("key", key.text.toString().trim())
            .putString("staff", staff.text.toString().trim())
            .putString("sim", if (sel <= 0) "" else sims.getOrNull(sel - 1)?.accountId.orEmpty())
            .putLong("since", since)
            .putBoolean("upload_rec", uploadRec.isChecked)
            .apply()
        url.setText(Prefs.cleanUrl(url.text.toString()))
    }

    /** Results show in a pop-up as well as the banner, which may be scrolled out of view. */
    private fun tell(msg: String) {
        status.text = msg
        scroll.smoothScrollTo(0, 0)
        Toast.makeText(this, msg, Toast.LENGTH_LONG).show()
    }

    private fun test() {
        val u = Prefs.cleanUrl(url.text.toString())
        val k = key.text.toString().trim()
        if (u.isEmpty() || k.isEmpty()) return tell("Enter the server address and sync key first")
        tell("Testing connection…")
        Thread {
            val msg = CallSync.ping(u, k)
            runOnUiThread {
                tell(if (msg.contains("key is wrong"))
                    "$msg. Check look-alike characters: l (L) vs 1, O vs 0, I (i) vs l" else msg)
                if (msg.startsWith("Connected")) syncNow()
            }
        }.start()
    }

    private fun syncNow() {
        tell("Syncing…")
        Thread {
            val msg = try { CallSync.run(this) } catch (e: Exception) { "Sync failed: ${e.message}" }
            runOnUiThread {
                refresh()
                if (msg.startsWith("Sync failed")) tell(msg) else Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()
            }
        }.start()
    }

    private fun pickDate() {
        val cal = Calendar.getInstance().apply { if (since > 0) timeInMillis = since }
        DatePickerDialog(this, { _, y, m, d ->
            since = Calendar.getInstance().apply { set(y, m, d, 0, 0, 0); set(Calendar.MILLISECOND, 0) }.timeInMillis
            // moving the start date back means older calls need sending
            Prefs.of(this).edit().putLong("last_synced", 0L).apply()
            updateSinceText()
        }, cal.get(Calendar.YEAR), cal.get(Calendar.MONTH), cal.get(Calendar.DAY_OF_MONTH)).show()
    }

    private fun updateSinceText() {
        sinceBtn.text = if (since > 0) dayFmt.format(Date(since)) else "All calls on this phone"
    }

    // ---------- tiny view helpers ----------
    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    private fun heading(t: String) = TextView(this).apply {
        text = t; textSize = 17f; setTypeface(typeface, Typeface.BOLD); setPadding(0, dp(22), 0, dp(4))
    }

    private fun label(t: String) = TextView(this).apply {
        text = t; textSize = 13f; setTextColor(muted); setPadding(0, dp(10), 0, 0)
    }

    private fun field(root: LinearLayout, hint: String, value: String?, type: Int): EditText {
        root.addView(label(hint))
        return EditText(this).apply {
            setText(value.orEmpty()); inputType = InputType.TYPE_CLASS_TEXT or type; isSingleLine = true
        }.also { root.addView(it) }
    }

    private fun button(t: String, primary: Boolean = false, onClick: () -> Unit) = Button(this).apply {
        text = t
        if (primary) { setBackgroundColor(green); setTextColor(Color.WHITE) }
        setOnClickListener { onClick() }
    }

    private fun row(vararg views: View) = LinearLayout(this).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        setPadding(0, dp(16), 0, 0)
        views.forEachIndexed { i, v ->
            addView(v, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                if (i > 0) marginStart = dp(8)
            })
        }
    }
}
