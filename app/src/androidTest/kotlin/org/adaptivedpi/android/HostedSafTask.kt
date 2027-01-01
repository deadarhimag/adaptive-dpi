package org.adaptivedpi.android

private const val APP = "org.adaptivedpi.android"
private val historyHeader = Regex("""(?m)^[ \t]*\*[ \t]*Hist\b[^\r\n]*""")
private val history = Regex(
    """[ \t]*\*[ \t]+Hist[ \t]+#\d+:[ \t]+ActivityRecord\{([a-f0-9]+) u(\d+) ([^/\s{}]+)/([^\s{}]+) t([1-9]\d*)\}(?:[ \t]+[^\r\n]*)?""",
)
private val stateField = Regex("""\b(?:mState|state)[ \t]*=""")
private val stateValue = Regex("""(?:mState|state)=([A-Z_]+)(?=\s|$)""")
private val savedField = Regex("""\b(?:mHaveState|haveState)[ \t]*=""")
private val savedValue = Regex("""(?:mHaveState|haveState)=(true|false)(?=\s|$)""")
private val resultField = Regex("""\bresultTo[ \t]*=""")
private val resultTo = Regex("""resultTo=ActivityRecord\{([a-f0-9]+) u0 org\.adaptivedpi\.android/(?:org\.adaptivedpi\.android)?\.MainActivity t([1-9]\d*)\}(?=\s|$)""")
private const val CREATE_DOCUMENT = "intent={act=android.intent.action.CREATE_DOCUMENT "
private val documentsPackages = setOf("com.android.documentsui", "com.google.android.documentsui")

internal data class SafTask(
    val task: String,
    val appRecord: String,
    val appState: String,
    val savedState: Boolean,
    val pickerRecord: String?,
    val pickerState: String?,
    val pickerReturnsToApp: Boolean,
) {
    fun hasOpenPicker() = appState == "STOPPED" && keepsOpenPicker()

    fun keepsOpenPicker() =
        appState in setOf("STOPPED", "DESTROYED") && savedState &&
            pickerRecord != null && pickerState == "RESUMED" && pickerReturnsToApp

    fun samePicker(origin: SafTask) =
        task == origin.task && appRecord == origin.appRecord && pickerRecord == origin.pickerRecord

    fun resumedWithoutPicker(origin: SafTask) =
        task == origin.task && appRecord == origin.appRecord &&
            appState == "RESUMED" && pickerRecord == null
}

internal fun parseSafTask(dump: String): SafTask? {
    val headers = historyHeader.findAll(dump).toList()
    // Validate every Hist header before looking for an absent app or picker.
    val records = headers.map { history.matchEntire(it.value) ?: return null }
    val appIndex = records.indices.singleOrNull { records[it].groupValues[3] == APP } ?: return null
    val app = records[appIndex]
    if (app.groupValues[2] != "0" || app.groupValues[4] !in setOf(".MainActivity", "$APP.MainActivity")) return null
    val task = app.groupValues[5]
    val appRecord = app.groupValues[1]
    fun body(index: Int): String {
        val next = headers.getOrNull(index + 1)
        return dump.substring(headers[index].range.last + 1, next?.range?.first ?: dump.length)
    }

    val appBody = body(appIndex)
    val appState = appBody.field(stateField, stateValue)?.groupValues?.get(1) ?: return null
    val savedFields = savedField.findAll(appBody).toList()
    val saved = when (savedFields.size) {
        0 -> false
        1 -> (savedValue.matchAt(appBody, savedFields.single().range.first)
            ?: return null).groupValues[1] == "true"
        else -> return null
    }

    val pickers = records.indices.filter { records[it].groupValues[3] in documentsPackages }
    if (pickers.size > 1) return null
    val pickerIndex = pickers.singleOrNull()
        ?: return SafTask(task, appRecord, appState, saved, null, null, false)
    val picker = records[pickerIndex]
    if (picker.groupValues[2] != "0" || picker.groupValues[5] != task) return null
    val pickerBody = body(pickerIndex)
    if (!pickerBody.lineSequence().any { it.trimStart().startsWith(CREATE_DOCUMENT) }) return null
    val pickerState = pickerBody.field(stateField, stateValue)?.groupValues?.get(1) ?: return null
    val target = pickerBody.field(resultField, resultTo) ?: return null
    val returnsToApp = target.groupValues[1] == appRecord && target.groupValues[2] == task
    return SafTask(task, appRecord, appState, saved, picker.groupValues[1], pickerState, returnsToApp)
}

private fun String.field(key: Regex, value: Regex): MatchResult? =
    key.findAll(this).singleOrNull()?.let { value.matchAt(this, it.range.first) }
