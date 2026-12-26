# adaptive-dpi for Android — User Guide

*English reference guide. Screen names, buttons and messages are given in English here. Your build may display them in Russian.*

## 1. What the app does

adaptive-dpi works with network connections directly on your phone using Android’s built-in VPN feature. It requires neither root access nor a connection to an external VPN server.

This guide covers the build with adaptive navigation and the updated Settings menu. It includes a VPN test session, experimental data transfer modes and diagnostic tools.

**An active VPN session does not necessarily mean that the website or app you want to use is working.** Even when your phone sends and receives data, the content you expect may still be unavailable.

The app also cannot guarantee a change to your public IP address or access to content subject to regional restrictions.

### Finding your way around

Look for the three main sections in the navigation menu. Depending on the window size, the menu is at the bottom or at the side.

| Section | What you can do |
|---|---|
| **Home** | Check the VPN status, start a test session or stop the VPN. |
| **Diagnostics** | Review events, errors and data transfer measurements, and prepare a report. |
| **Settings** | Change the app’s appearance, go to Android notification settings, and find experimental modes and app information. |

### What you can find in Settings

Tap **Settings** in the navigation menu. Settings has four sections.

- **Appearance** lets you choose a theme, a colour palette and a black background for dark mode.
- **Notifications** explains service and error notifications. The **Notification settings** button takes you to the Android notification settings for adaptive-dpi when available.
- **Developer tools** contains the experimental modes. See “Which apps use the VPN” for details about the connections they cover.
- **About** shows the app version, build information, a **Project on GitHub** button and links under **Licenses**. If the app cannot open a link, it displays “Could not open the link”.

To return from a section, tap **Back to Settings** or use Android’s Back action. From the Settings menu, tap **Back to Home** or use Android’s Back action to return to the Home screen.

### Changing the app’s appearance

Open **Settings → Appearance**.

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

To change your choice, go to **Settings → Notifications → Notification settings**. The last button takes you to the Android notification settings for adaptive-dpi when available.

Whether Android asks again depends on the current permission and saved settings. If the app could not save information about an earlier request, the request may appear again.

### What you decide

You decide whether to start the VPN, switch from another VPN connection, use experimental modes, save reports and share them with someone.

Granting VPN permission does not give consent to send diagnostic reports. You can view the logs without sharing them.

## 3. Starting and stopping the VPN

### Starting a session

1. Open **Home**.
2. Tap **Start test session**.
3. If Android displays a permission request, decide whether to allow the connection.
4. Wait for the status on the Home screen to change.

If you see “Test session active”, Android has created a test VPN connection. In this mode, traffic from other apps continues to use its usual network connection.

### Understanding the messages on the Home screen

| Message | What it means |
|---|---|
| No active VPN session for this app | This app has no active VPN session. |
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

The disconnection notification may appear before the VPN has finished stopping. Tapping the notification itself or **Turn on again** requests another connection attempt. If the previous session is still stopping, the attempt may not go ahead.

Wait for the previous session to end. If necessary, start a test session from the Home screen.

The app does not automatically turn the VPN back on after permission is revoked. Starting again does not guarantee that your previous experimental mode will be restored.

### What happens when you reopen the app

If the app continued running, you may see the same session when you return to it.

Simply opening the app does not start a new VPN session. A restored screen also does not guarantee that the previous connection is still active.

After restarting your phone, or if Android has stopped the app, check the status on the Home screen. If the VPN is off and you need a connection, start it yourself.

Always-on VPN support is disabled for adaptive-dpi in the current version. You should not rely on the app to restore the connection automatically after a failure.

### If you see a failure message

The app may detect that a previous session did not end normally. This can happen after you force-stop the app.

The time recorded for this event may be when the app detected the interruption. The exact time and cause of the interruption may be unknown.

A separate entry about an app error or a process exit reason reported by Android does not necessarily mean that the VPN was active at the time.

A message about an earlier failure may appear on the Home screen. If several events are available, the app selects one based on priority.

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

Wait for the log to finish loading. The list shows the available VPN events. If the history is incomplete and no events are available to display, the app shows a message.

Tap an event to open its details. Depending on the window width, the details appear in a dialog or alongside the list. Some information, such as the session ID or diagnostic code, may be unavailable.

### Understanding warnings about incomplete data

| Message or situation | What you can conclude |
|---|---|
| Loading log | The app is still reading the log. Wait for the result. |
| Empty log with no warnings | There are currently no entries in the available history. |
| The history is incomplete. No events are available to display. | There are no readable entries to show. The message cannot tell you whether events occurred. |
| Damaged entries | Some saved information could not be read. |
| Standard or critical events dropped | Some events are missing from the available history. |
| Log read or write error | The displayed information may be incomplete or may no longer be available after the app restarts. |

You cannot simply add the number of unreadable entries and the number of dropped events to the total. The details of the missing events may be unknown.

### Error log

Select an entry and tap **Technical details**.

The details may include the time, a description of the error, the stage at which it occurred, the VPN status and additional information about how the session ended.

An entry describes a past event. It may remain in the log after the problem has gone away.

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

1. Open the main **Settings** screen.
2. Tap **Clear all logs**.
3. Confirm permanent deletion or tap **Cancel**.

This clears the VPN event log, error log and transport log, including their buffers and private report drafts. New events appear after clearing. The active VPN session continues. Settings, themes, Android system history, saved documents and shared attachments are kept. If a previously authorized document save is still in progress, log clearing continues and the app reports that the save outcome is unknown.

If clearing is only partially confirmed, the app lists the affected sources. You can retry from the same screen. The app tells you if private reports may become available again after a restart.

### Clearing only the VPN event log

1. Open **Diagnostics**.
2. Find the **VPN event log** and wait for it to load.
3. Tap **Clear log** if the button is available.
4. Make sure you want to delete the history, then confirm.

After the history loads, the **Clear log** button appears if there is at least one entry or the app detects a storage error.

If the only information remaining is a count of dropped events, the button does not appear.

To keep the entries, tap **Cancel** or dismiss the confirmation dialog.

Clearing the log affects the entire VPN event log. A successful clear also resets the saved count of unreadable entries for this log.

### What remains after you clear the log

- The error log and transport log.
- App settings.
- Information about dropped events that is still in the running app’s memory.
- Previously prepared reports.
- Saved documents, shared attachments and copies held by recipients.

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

In a failure message on the Home screen, **Export report for one event** opens a report about the event shown.

If a transport summary is available, it is included in the general report. Detailed transport entries are exported separately.

### What you can review before sharing

When you export general diagnostics, an individual error, an event from the Home screen or the transport log, the app opens a scrollable preview if it can prepare the report. Review the text, then choose **Save** or **Share**. The app uses the text from that preview for the action you choose.

If the app prepares a report again after the screen is recreated, review the new preview before confirming. Its contents may differ if the history has changed.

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

“Report saved” means that the app finished writing the report without recording an error. If the document is important, open it in the location you selected and check its contents.

The app prepares the text before you confirm, including when you export the transport log. The contents may change if you open the export again.

### Sharing a report

Tap **Share**. Before selecting an app, make sure you are comfortable giving it access to the report.

**The selected app may gain access to the attachment as soon as you select it.** What happens next depends on that app. If it asks you to choose a recipient or confirm that you want to send the report, check your choice carefully. There may be no additional confirmation.

adaptive-dpi cannot confirm whether the selected app read the file or saved a copy, or whether the intended recipient received or read the report.

### What happens if you cancel

| When you cancel or stop | What happens |
|---|---|
| Before selecting **Save** or **Share** | The export dialog closes. The app does not start saving an external document or sharing the report. |
| In the system location picker, before writing begins | Writing does not begin. For a normally prepared report, the app requests deletion of the temporary snapshot. |
| In the location picker when the app detects a previously interrupted write | The prepared snapshot may be kept so you can try saving it again. |
| You close the system sharing dialog before selecting an app | The temporary attachment that adaptive-dpi has already prepared may remain in the app. |
| You stop after selecting an app | The selected app may already have accessed the attachment or saved a copy. Closing the window does not establish whether the report was sent, delivered or read. |
| In the preview of a previously prepared report | The app returns to the retry prompt. |
| In the retry prompt | The app abandons the retry and requests deletion of the local snapshot. |

If you cancel the export options for an individual error, you return to the error details. If you then close the error dialog itself, the app will try to record an acknowledgement for that event.

### If saving is interrupted

If the app closes or an error occurs while writing, the document you selected may be empty, partially written or already complete.

1. Check the document in the location you selected.
2. If the confirmed snapshot is available and the app offers **Retry saving**, tap it to try again.
3. If the app offers **Report preview** instead, review the saved snapshot first. Then explicitly choose **Save** or **Share**.
4. If the earlier report is unavailable, open a new export if needed. The app will show a new snapshot for confirmation. When the app process ends, the earlier transport snapshot may no longer be available.

The app does not repeat an interrupted write automatically. You can retry if the snapshot and the information about the earlier operation are still available.

Dismissing the retry prompt discards the retry. If the app cannot prepare an attachment from the retry preview or open the system share dialog, the prompt may return. Once the system dialog opens, the app completes its local share attempt. Android and the selected app handle what happens next.

Saving again may create an additional external document. An export error may also appear in the error log.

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

### Why does an already saved copy contain old entries?

Clearing all logs applies to the app’s logs and private drafts. A file that was already saved or shared keeps the contents it had when it was exported.

### What should I do if I do not know the result of an action?

First, check the current status and any warnings.

If the VPN is still stopping, wait for it to finish. If there is a long delay, follow the instructions under **Disconnecting the VPN in Android settings**. If resource release for the previous session is unconfirmed, you cannot start a new session. See Section 3 for the steps to follow.

If you are unsure whether a report was saved, check the selected document before trying again. If you have already selected an app to share the report with, it may have gained access to the attachment. Closing the window does not guarantee that sharing was cancelled.
