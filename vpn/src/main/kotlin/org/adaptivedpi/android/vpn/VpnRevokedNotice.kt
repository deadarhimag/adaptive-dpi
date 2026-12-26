package org.adaptivedpi.android.vpn

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build

/**
 * Уведомление после `onRevoke`. Причину отзыва Android не сообщает: так выглядят и включение другого VPN,
 * и отключение в системных настройках, поэтому текст нейтральный. VPN обратно автоматически не включается.
 */
internal object VpnRevokedNotice {
    private const val CHANNEL_ID = "vpn_revoked"
    private const val NOTIFICATION_ID = 3
    private const val RESTART_SCHEME = "adaptive-dpi-restart"
    private var restartAction: PendingIntent? = null

    fun ticket(intent: Intent): String? = intent.data?.takeIf { it.scheme == RESTART_SCHEME }?.schemeSpecificPart

    fun show(context: Context, ticket: String) {
        runCatching {
            val localized = VpnNotificationLanguage.context(context)
            val manager = context.getSystemService(NotificationManager::class.java) ?: return
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
                context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
            ) return
            if (!manager.areNotificationsEnabled()) return
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL_ID, localized.getString(R.string.vpn_revoked_channel), NotificationManager.IMPORTANCE_DEFAULT),
            )
            val launch = context.packageManager.getLaunchIntentForPackage(context.packageName) ?: return
            launch.addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            val status = PendingIntent.getActivity(context, 0, launch, PendingIntent.FLAG_IMMUTABLE)
            val restart = PendingIntent.getActivity(
                context, 0,
                Intent(launch).setAction(VpnController.ACTION_RESTART)
                    .setData(Uri.fromParts(RESTART_SCHEME, ticket, null)),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_ONE_SHOT,
            )
            restartAction?.cancel()
            restartAction = restart
            val message = localized.getString(R.string.vpn_revoked_message)
            manager.notify(
                NOTIFICATION_ID,
                Notification.Builder(context, CHANNEL_ID)
                    .setSmallIcon(R.drawable.ic_vpn_notification)
                    .setContentTitle(localized.getString(R.string.vpn_revoked_title))
                    .setContentText(message)
                    .setStyle(Notification.BigTextStyle().bigText(message))
                    .setContentIntent(status)
                    .addAction(Notification.Action.Builder(null, localized.getString(R.string.vpn_revoked_restart), restart).build())
                    .setAutoCancel(true)
                    .setCategory(Notification.CATEGORY_STATUS)
                    .setVisibility(Notification.VISIBILITY_PRIVATE)
                    .build(),
            )
        }
    }

    /** Новый сеанс делает уведомление устаревшим. */
    fun cancel(context: Context) {
        runCatching { restartAction?.cancel() }
        restartAction = null
        runCatching { context.getSystemService(NotificationManager::class.java)?.cancel(NOTIFICATION_ID) }
    }
}
