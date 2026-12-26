# adaptive-dpi for Android — User Guide

[Русский](USER_GUIDE_RU.md) · English · [Español](USER_GUIDE_ES.md) · [Deutsch](USER_GUIDE_DE.md)

*The interface in the `main` build is in Russian. English screen names, buttons and messages are from the local 2.4g candidate. Differences that affect the steps are marked below.*

## 1. What the app does

adaptive-dpi works with network connections directly on your phone using Android’s built-in VPN feature. It requires neither root access nor a connection to an external VPN server.

The `main` build includes a VPN test session, experimental data transfer modes and diagnostic tools.

**An active VPN session does not necessarily mean that the website or app you want to use is working.** Even when your phone sends and receives data, the content you expect may still be unavailable.

The app also cannot guarantee a change to your public IP address or access to content subject to regional restrictions.

### Finding your way around

In the `main` build, use the bottom navigation menu. In the local 2.4g candidate, the menu may also appear at the side depending on the window size.

| Section | What you can do |
|---|---|
| **Home** | Check the VPN status, start a test session or stop the VPN. |
| **Diagnostics** | Review events, errors and data transfer measurements, and prepare a report. |
| **Settings** | Change the app’s appearance, go to Android notification settings, and find experimental modes and app information. |

### What you can find in Settings

In the `main` build, open **Settings** («Настройки»). Theme and notification controls are on that screen. **Developer tools** («Для разработчика») opens the experimental modes, and **About** («О приложении») shows the build information and links. To find this guide, tap **Project on GitHub** («Проект на GitHub») under **About** and open the [documentation section in the README](../README.md#документация).

**Local 2.4g candidate.** Settings has separate sections:

- **Appearance** lets you choose a theme, a colour palette and a black background for dark mode.
- **Notifications** explains service and error notifications. The **Notification settings** button takes you to the Android notification settings for adaptive-dpi when available.
- **Developer tools** contains the experimental modes. See “Which apps use the VPN” for details about the connections they cover.
- **About** shows the app version, build information, a **Project on GitHub** button and links under **Licenses**. If the app cannot open a link, it displays “Could not open the link”.

To return from a section, tap **Back to Settings** or use Android’s Back action. From the Settings menu, tap **Back to Home** or use Android’s Back action to return to the Home screen.

### Changing the app’s appearance

In the `main` build, choose **System** («Системная»), **Light** («Светлая») or **Dark** («Тёмная») under **Theme** («Тема») in **Settings**.

**Local 2.4g candidate.** Open **Settings → Appearance**.

- Under **Theme**, choose **System**, **Light** or **Dark**. **System** follows Android’s light or dark theme.
- Under **Palette**, choose **Classic**, **Ocean**, **Lavender**, **Graphite** or **Amber**.
- The **AMOLED black background in dark mode** switch makes the background black when the app is using dark mode. It also applies if you select **System** and Android is using its dark theme.

The app displays your new choice while saving it automatically. You may see “Saving appearance…” during the write. If saving succeeds, the app uses your saved choice the next time it starts, provided it can read the settings.

If the app cannot save your latest choice, it shows an error and displays the last confirmed appearance again. It may still be unclear which settings were written to the device.

If the app cannot read the settings, it uses the system theme and the Classic palette. Tap **Retry reading** to try loading the settings again. The appearance options become available after the settings load successfully.

## 2. Permissions and your choices

### VPN permission

When you start the VPN, Android may ask you to allow the app to create a VPN connection. This is a system request.

If you agree, confirm the request. The app will check whether VPN permission is available and attempt to start a session.

If you decline or dismiss the request, the connection will not be established. The app may display “VPN permission not granted”. This message can also mean that the request was cancelled.

If VPN permission has already been granted and is still available, Android may skip the request.

Stopping the VPN normally does not, by itself, mean that permission has been revoked.

### If another VPN is already running

When you try to start a session, you may see “VPN detected. Owner unknown”.

- **Switch** — Allow the app to attempt to switch VPN connections. Android may ask for your consent separately.
- **VPN settings** — View the system settings for VPN connections.
- **Cancel** — Cancel the attempt to switch.

If you need to keep your existing connection, select **Cancel**.

The app cannot always identify which VPN is in use. If no warning appears, a successful start is still not guaranteed.

### If VPN configuration is restricted

“VPN configuration restricted” means that Android restricts changes to VPN settings for your current profile.

Open VPN settings. If your phone is managed by an organisation, you may need help from its administrator.

If Android does not display the expected request, check the **Always-on VPN** and **Block connections without VPN** system settings. Consider the policies that apply to your device before changing them.

### Notification permission

On Android 13 and later, you may see a separate notification permission request when starting the VPN.

You can decline this request. You can still start the VPN, although some notifications may be missing from the Android notification shade.

To change your choice, tap **Notification settings** («Настроить уведомления») in **Settings**. In the local 2.4g candidate, the button is under **Notifications**. It opens the Android notification settings for adaptive-dpi when available.

Whether Android asks again depends on the current permission and saved settings. If the app could not save information about an earlier request, the request may appear again.

### What you decide

You decide whether to start the VPN, switch from another VPN connection, use experimental modes, save reports and share them with someone.

Granting VPN permission does not give consent to send diagnostic reports. You can view the logs without sharing them.

## 3. Starting and stopping the VPN

### Starting a session

1. Open **Home**.
2. Tap **Start test session**.
3. If Android displays a permission request, decide whether to allow the connection.
4. Check the status on the Home screen. “Test session active” confirms that the session has started.

At this point, Android has created a test VPN connection. In this mode, traffic from other apps continues to use its usual network connection.

### Understanding the messages on the Home screen

The table uses labels from the local 2.4g candidate. The `main` build displays them in Russian. For permission denied, permission revoked and a VPN error, look for «Разрешение отклонено», «Разрешение отозвано» and «VPN отключён из-за ошибки», respectively.

| Message | What it means |
|---|---|
| No active VPN session for this app | This app has no active VPN session. Check Diagnostics separately for information about how the previous session ended, resource release and data transfer. |
| Awaiting consent | The app is waiting for the result of the Android permission check. |
| VPN start requested | VPN start requested. Readiness has not yet been confirmed. |
| Test session active | A test VPN connection has been created. |
| TUN interface created. Starting experimental transport | The virtual network connection has been created. The app is still preparing to transfer data. |
| Experimental transport ready | The experimental transport is ready to transfer data. |
| Stopping VPN | The app is ending the session. |
| VPN permission not granted | Consent was not granted. The request may have been cancelled. |
| VPN permission is no longer available | The app can no longer use the previous VPN permission. The exact reason may be unknown. |
| VPN failed to start | An error occurred during one of the startup stages. |
| VPN error | A VPN operation ended with an error. Check whether the app has confirmed that the previous session has ended. |

An error can occur before the app begins transferring data. A single message cannot establish the cause of a network problem.

### Stopping the VPN

Tap **Stop VPN** on the Home screen or **Stop** in the VPN service notification, if available.

Wait for the VPN to finish stopping. Tapping the button repeatedly will not speed up the process.

After a normal, successful stop, the Home screen displays **No active VPN session for this app**. If you see an error instead, check for warnings about how the session ended.

If you request a stop during startup, the app may still need time to finish operations that have already begun.

### If stopping takes longer than expected

A delay warning means that one of the steps is taking longer than expected. The stop is still in progress and may finish on its own.

A delay can also occur after a startup error, even if “Stopping VPN” never appeared.

If the VPN takes a long time to stop, follow the instructions under **Disconnecting the VPN in Android settings** on the Home screen or in **Diagnostics**.

### If the end of the previous session is unconfirmed

If you see **“Resource release for the previous session is unconfirmed”**, you cannot start a new session.

1. Open **Diagnostics** and review the information about how the session ended.
2. If the warning remains, tap **Open VPN settings**.
3. Find adaptive-dpi-android in Android’s VPN settings and disconnect it if the connection is still active.
4. If that does not help, force-stop the app in Android settings and open it again.
5. Check the current status before trying again.

If the app cannot open the system settings, open Android’s **Settings** app and find the VPN section manually.

If Android is set to block connections without a VPN, internet access may remain unavailable after the VPN stops.

## 4. Which apps use the VPN

The current version supports three modes.

| Mode | Connections affected |
|---|---|
| Test session | Uses Android’s VPN connection. Traffic from other apps follows its usual network path. |
| Experimental local transport | Only connections from adaptive-dpi itself to a single private IPv4 address. |
| App traffic · experimental mode | IPv4 connections from the selected app, including TCP, UDP and DNS. |

You can find the experimental modes under **Settings → Developer tools**. While an experimental mode is active, IPv6 is blocked for the app covered by that mode.

The single-app mode uses the **Package name of the installed app** field. A package name is the identifier Android uses for an app. It may differ from the name displayed below the app’s icon on your phone.

The app must be installed in your current Android profile. A suitable network connection is also required. Entering the correct package name does not guarantee that the session will start successfully.

If the underlying network is lost or changes, the experimental session may stop.

This version does not include a general-purpose mode covering all apps. The “Smart bypass” heading on the Home screen does not, by itself, confirm that the app is automatically selecting network adjustments.

### How to tell whether data is being transferred

Open **Diagnostics** and check the network engine status.

| Message | What the app can confirm |
|---|---|
| The network engine is not connected yet | No transport data is available. This is expected during a test session. |
| Transport ready, two-way data transfer unconfirmed | The transport is ready. Two-way data transfer has not yet been confirmed. |
| Two-way data transfer observed through TUN | The app observed data being sent and received during the session. |
| Transport activity is unconfirmed by this snapshot | The available measurements no longer confirm transport activity. |
| Transport shutdown unconfirmed | The app has not received enough information to confirm that the transport has shut down. |

If the app reports a delay in updating the measurements, wait for the status to update. A delay alone does not establish that the engine has stopped responding.

**The clearest sign of a useful result is that the app you want to use actually does what you expect.** For example, the intended page opens and displays the expected content.

Establishing a secure connection confirms that the connection could be made. It does not guarantee that you received the expected content. The counters alone cannot establish why a particular website or service is unavailable.

## 5. Notifications, reopening the app and failures

### Notifications you may see

- The **VPN service notification** lets you open the app and stop the session if the stop action is available.
- A **notification that Android disconnected the VPN** may offer to turn the VPN back on.
- A **critical error notification** may open details of the event.

Whether notifications appear depends on Android permissions, app settings and individual notification categories.

The experimental session notification may use a general description that does not reflect the selected mode. Check the app to see which connections the session actually covers.

Errors may have occurred even if you received no notification. When the same error occurs repeatedly, the app may temporarily suppress further notifications.

### If Android revokes VPN permission

When Android revokes VPN permission, the app begins stopping the VPN. The exact reason for the revocation may be unknown.

In the `main` build, the disconnection notification may appear before the VPN has finished stopping. Tapping the notification itself or its restart button requests another connection attempt. If the previous session is still stopping, the attempt may not go ahead.

Wait for the previous session to end. If necessary, start a test session from the Home screen.

The app does not automatically turn the VPN back on after permission is revoked. Starting again does not guarantee that your previous experimental mode will be restored.

In the integrated local candidate, the notification can only appear after the VPN has finished stopping. Tapping the notification opens the app so you can check the status. To request a new session, tap **Turn on again** if that action is available, or start a test session from Home. Android may ask for permission again.

### What happens when you reopen the app

If the app continued running, you may see the same session when you return to it.

Simply opening the app does not start a new VPN session. A restored screen also does not guarantee that the previous connection is still active.

After restarting your phone, or if Android has stopped the app, check the status on the Home screen. If the VPN is off and you need a connection, start it yourself.

Always-on VPN support is disabled for adaptive-dpi in the current version. You should not rely on the app to restore the connection automatically after a failure.

### If you see a message about an interrupted session

When you reopen the app, it may find signs of an unfinished session. This can happen after you force-stop the app. In the 2.4g candidate, the notice on Home may say **The VPN session stopped unexpectedly**. The reason for the interruption may be unknown.

The time recorded for this event may be when the app detected the interruption. The exact time of the interruption may be unknown.

A separate entry about an app error or a process exit reason reported by Android does not necessarily mean that the VPN was active at the time.

If the app knows about several such events, it shows one on Home based on priority. If the notice offers **Turn on VPN** (labelled «Включить» in the `main` build), tapping it requests a new test session. Check the status on Home to see whether it started.

### What happens when you dismiss a message

| Action | Effect |
|---|---|
| Dismiss a critical error notification from the notification shade | The notification disappears. Dismissing it does not delete or acknowledge the log entry. |
| Open a critical error notification or view event details | You can review the available event details. Opening them alone does not record an acknowledgement. |
| Close an individual error dialog | The app tries to record an acknowledgement for that event. |
| Close the failure message on the Home screen | The app tries to acknowledge all applicable failure messages in the available list at once. |

The app saves acknowledgements in the background. If saving fails, a message may appear again when you reopen the app. When several events are involved, only some acknowledgements may be saved.

Closing a message does not delete the log entry or resolve the underlying problem.

If you open an old critical error notification, check the time and description of the event displayed. The original entry may have disappeared from the limited history, and the app may have opened another available error.

## 6. Understanding diagnostics

The **Diagnostics** section contains three logs. Each answers a different question.

- The **VPN event log** shows the sequence of actions and events associated with the VPN connection.
- The **Error log** contains information about recorded problems.
- The **Transport log** contains information about individual data transfer operations.

The app keeps a limited history. New entries may replace older ones.

### VPN event log

| Level | Meaning |
|---|---|
| Info | Informational events, such as the start of the startup process or the end of a session. |
| Warning | Events that may need attention, such as a network change or a cancelled request. |
| Error | Recorded operation failures or other errors. |

Tap an event to open its details. In the `main` build, the details open in a dialog. Some information, such as the session ID or diagnostic code, may be unavailable.

### Understanding warnings about incomplete data

| Message or situation | What you can conclude |
|---|---|
| Loading log | The app is still reading the log. Wait for the result. |
| Empty log with no warnings | There are currently no entries in the available history. |
| Incomplete data | Only the entries the app could retrieve are included in the count. |
| Entry count unknown | No entries are available to count. The app cannot confirm that no events occurred. |
| Damaged entries | Some saved information could not be read. |
| Standard or critical events dropped | Some events are missing from the available history. |
| Log read or write error | The displayed information may be incomplete or may no longer be available after the app restarts. |

You cannot simply add the number of unreadable entries and the number of dropped events to the total. The details of the missing events may be unknown.

### Error log

Select an entry and tap **Technical details**.

The details may include the time, a description of the error, the stage at which it occurred, the VPN status and additional information about how the session ended.

An entry describes a past event. It may remain in the log after the problem has gone away.

You can read the available entries. They may cover only part of the error history.

Even after the app successfully records a new error, previously lost information may remain unavailable.

### Data transfer measurements

| Measurement | What it shows |
|---|---|
| TUN packets | The number of packets sent and received through the virtual VPN connection. |
| Direct path bytes | The amount of data sent and received on the part of the connection leading to the network. |
| Connections | The number of active connections counted by the app at the time of measurement. |
| Opened and closed | Separate counts of connections opened and connections closed. |
| Errors | The number of recorded failures of individual operations. |

**Preliminary session data** may change. It may remain preliminary even after the session stops if the app could not obtain final measurements.

**Final session data** applies to the completed session. It does not confirm that every connection succeeded.

Do not treat a missing measurement as zero.

### Transport summary and log

The summary may show information about the current or last saved session. Check which session the figures refer to. An older entry marked “current” does not, by itself, establish that the VPN is running now.

Operation failures are classified as expected, unexpected or unknown. The number of failures does not tell you how many websites are unavailable.

The app may merge repeated events and drop some details. As a result, the number of rows, the number of repetitions and the total number of operation failures may differ.

The app initially displays up to 15 available entries. Tap **Show more** to display additional entries if available.

The number of entries saved on disk may differ from the number of rows on the screen. If a storage error is reported, even an empty list or a disk size of zero cannot confirm that no events occurred.

If the engine measurements and the summary differ, keep in mind that the app may have collected them at different times.

## 7. Clearing your history

1. Open **Diagnostics**.
2. Find the **VPN event log** and wait for it to load.
3. Tap **Clear log** if the button is available.
4. Make sure you want to delete the history, then confirm.

After the history loads, the **Clear log** button appears if there is at least one entry or a storage error has been detected.

If the only information remaining is a count of dropped events, the button does not appear.

To keep the entries, tap **Cancel** or dismiss the confirmation dialog.

Clearing the log affects the entire VPN event log, including all saved entries. A successful clear also resets the saved count of unreadable entries for this log.

### What remains after you clear the log

- The error log and transport log.
- App settings.
- Information about dropped events that is still in the running app’s memory.
- Previously prepared reports.
- Saved documents, shared attachments and copies held by recipients.

The current version has no separate user controls for clearing the error log or transport log.

After a successful clear, the warning about dropped events may remain while the **Clear log** button disappears. This alone does not mean that the old entries are still present.

If you see “Could not clear the VPN event log”, deletion is unconfirmed. Check the available history again. Closing the screen after confirming the action may leave the clearing operation in progress.

### How long history is kept

The VPN event log and transport log have storage limits. There is no fixed deadline for deleting all their entries.

The error log has a seven-day age limit when the app can reliably determine how old an entry is. This may not always be possible after you restart your phone.

Older entries may disappear sooner if the log fills up. Some information may remain longer than the stated age limit.

## 8. Saving and sharing diagnostics

### Choosing the right report

| What you need | Where to find it | What it includes |
|---|---|---|
| General information about how the app is working | Diagnostics → Export diagnostics | App and phone information, VPN status, available measurements, the transport summary if available, VPN events and errors. |
| Details of one error | Error log → Select an entry → Technical details → Export error report | Information about the selected event only. |
| Detailed information about data transfer | Transport log → Export transport log | The transport summary, if available, and the available saved transport entries. |

The failure message on the Home screen can open a report for one event. In the `main` build, the button is labelled «Отправить журнал ошибок». In the local 2.4g candidate, it is labelled **Export report for one event**.

If a transport summary is available, it is included in the general report. Detailed transport entries are exported separately.

### What you can review before sharing

When you select **Export diagnostics**, the app displays the text of the general report. You can scroll through it and read it. The app uses the displayed text when you save or share the report.

You can read an individual error report under **Technical details** for that error.

In the `main` build, exports from the failure message on Home and from the transport log open without a full preview. To review the contents before sharing, save and open the report first. The local 2.4g candidate offers full previews in both cases.

In the integrated local candidate, the chosen language applies to the labels for interface actions. The technical text of the general report and individual error reports remains in Russian. The technical preview shows the same text as the saved or shared TXT file.

### What information a report may contain

Depending on the type of report, it may include the following information.

- Your device model, Android version and app build information.
- Event times and session IDs.
- VPN status and available information about system connection settings.
- Diagnostic codes, measurements and information about where an error occurred.

The logs are not designed to record network traffic content, passwords, destination addresses or names from DNS requests.

Technical information about your device and recorded events can still be sensitive. Do not assume that the report is completely anonymous. Share it only with your intended recipient.

### Saving a report

1. Open the type of report you need.
2. Tap **Save**.
3. Choose a location and document name in the Android system dialog.
4. Wait for the result.

“Report saved” means that the app finished writing the report without recording an error. Open the new text file in the location you selected and check that you can read it and that it contains the report you intended to save. If a file with that name already existed, Android may add a number in parentheses to the new file name. If you saw a preview, compare the saved text with it.

The app prepares the general report and individual error reports in advance. Even if the original history changes later, the prepared text may still contain earlier information.

The app generates the transport report during export. Its contents may differ the next time you export it.

### Sharing a report

Tap **Share**. Before selecting an app, make sure you are comfortable giving it access to the report.

**The selected app may gain access to the attachment as soon as you select it.** What happens next depends on that app. If it asks you to choose a recipient or confirm that you want to send the report, check your choice carefully. There may be no additional confirmation.

adaptive-dpi cannot confirm whether the selected app read the file or saved a copy, or whether the intended recipient received or read the report.

To send the copy you checked, save and open the file as described above. Then open the app you want to send it from, attach that file, check the recipient and send the message.

### What happens if you cancel

| When you cancel or stop | What happens |
|---|---|
| Before selecting **Save** or **Share** | The export dialog closes. No new file operation starts. |
| In the system location picker, before writing begins | Writing does not begin. For a normally prepared report, the app requests deletion of the temporary snapshot. |
| In the location picker when the app detects a previously interrupted write | The prepared snapshot may be kept so you can try saving it again. |
| You close the system sharing dialog before selecting an app | The temporary attachment that adaptive-dpi has already prepared may remain in the app. |
| You stop after selecting an app | The selected app may already have accessed the attachment or saved a copy. Closing the window does not establish whether the report was sent, delivered or read. |
| In the dialog offering to retry saving | The app abandons the retry and requests deletion of the local snapshot. |

If you cancel the export options for an individual error, you return to the error details. If you then close the error dialog itself, the app will try to record an acknowledgement for that event.

### If saving is interrupted

If the app closes or an error occurs while writing, the document you selected may be empty, partially written or already complete.

1. Check the document in the location you selected.
2. If the app offers **Retry saving**, decide whether you need another attempt.
3. To save the same general report or individual error report again, use that option.
4. If the previous report is no longer available, prepare a new one if needed.

Once writing has begun, the app does not automatically repeat the write. Whether you can try again depends on the availability of the temporary snapshot and information about the previous operation.

**Dismissing the retry dialog has the same effect as declining the retry.** If you need that particular snapshot, keep this in mind before closing the dialog.

Saving again may create an additional document outside the app. An export error may also appear in the error log.

### What happens to temporary files and external copies

When you open adaptive-dpi, it checks temporary report files and attachments. It performs an additional check when preparing a new report snapshot or an attachment for sharing.

During these checks, the app may try to delete eligible temporary files that are more than 24 hours old. A file is not guaranteed to disappear once 24 hours have passed.

Storage limits may cause some temporary snapshots to be deleted sooner. Files associated with an unfinished export may remain longer.

**Previously saved documents and copies held by recipients exist independently of the app.** Clearing the log, declining an export retry or closing an error message does not delete those copies.

If you copied report text to the clipboard, adaptive-dpi also has no control over how long that copy is kept.

## 9. Frequently asked questions

### The VPN is running, but the app I need still does not work. What should I check?

Check which mode is active. A test session does not route traffic from other apps through the VPN. If you are using an experimental mode, check its status, which connections it covers and any warnings in **Diagnostics**.

### Two-way data transfer was observed. Does that mean everything is working?

The app has confirmed that data was sent and received. Check whether the action you wanted to perform succeeds and whether you receive the expected content.

### Why is internet access still unavailable after I stopped the VPN?

After a normal, successful stop, the Home screen displays “No active VPN session for this app”. Check the Android VPN settings. Android may block connections without a VPN. Other network problems may also prevent internet access.

### Why did I receive no notification about a problem?

Check notification permission and the individual notification categories. Review the error log. Repeated events may occur without a new notification.

### Why did I see a failure message after closing the app myself?

The app may have detected that a previous session did not end normally. That entry alone cannot establish the exact reason the session ended.

### Why does a report still contain information after I cleared the VPN event log?

The report may have been prepared before you cleared the log. Clearing the VPN event log leaves other logs, previously prepared reports and external copies unaffected.

### What should I do if I do not know the result of an action?

First, check the current status and any warnings.

If the VPN is still stopping, wait for it to finish. If there is a long delay, follow the instructions under **Disconnecting the VPN in Android settings**. If resource release for the previous session is unconfirmed, you cannot start a new session. See Section 3 for the steps to follow.

If you are unsure whether a report was saved, check the selected document before trying again. If you have already selected an app to share the report with, it may have gained access to the attachment. Closing the window does not guarantee that sharing was cancelled.
