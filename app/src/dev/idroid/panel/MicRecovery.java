// SPDX-License-Identifier: GPL-3.0-or-later
package dev.idroid.panel;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.provider.Settings;

/** A previous opt-in lost its Android grant. Never request access on launch. */
final class MicRecovery {
    static final int SETTINGS = 397;

    static boolean missing(Context c) {
        return Device.current(c).iphone() && MicLink.optedIn(c) && !MicLink.enabled(c);
    }

    static Dialogs.Modal show(Activity activity, Runnable opened, Runnable proceed) {
        return Dialogs.builder(activity)
                .setTitle(R.string.mic_recovery_title)
                .setMessage(R.string.mic_recovery_body)
                .setPositiveButton(R.string.mic_recovery_settings, (d, w) -> {
                    // App details also works after Android stops showing the permission sheet.
                    Intent intent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                            Uri.fromParts("package", activity.getPackageName(), null));
                    try {
                        activity.startActivityForResult(intent, SETTINGS);
                        opened.run();
                    } catch (ActivityNotFoundException | SecurityException e) {
                        proceed.run();
                    }
                })
                .setNegativeButton(R.string.mic_recovery_disable, (d, w) -> {
                    MicLink.toggle(activity, false);
                    proceed.run();
                })
                .setNeutralButton(R.string.mic_recovery_skip, (d, w) -> proceed.run())
                .setOnCancelListener(d -> proceed.run())
                .show();
    }
}
