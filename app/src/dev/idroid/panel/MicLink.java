// SPDX-License-Identifier: GPL-3.0-or-later
package dev.idroid.panel;

import android.Manifest;
import android.app.Activity;
import android.content.Context;
import android.content.pm.PackageManager;
import android.media.AudioDeviceInfo;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.media.audiofx.AcousticEchoCanceler;
import android.media.audiofx.AudioEffect;
import android.os.SystemClock;
import android.system.ErrnoException;
import android.system.Os;
import android.system.OsConstants;
import android.system.StructPollfd;
import android.system.StructStat;
import android.util.Log;
import java.io.File;
import java.io.FileDescriptor;
import java.io.IOException;

final class MicLink {
    private static final String KEY = "guestMicrophone";
    private static final String MAC_KEY = "macMicrophone";
    static final String INPUT_MODE = "macMicrophoneMode";
    static final int REQUEST = 396;
    private static final String PCM = "mic-pcm.fifo";
    private static final String DEMAND = "mic-demand.fifo";
    private final MainActivity panel;
    private final File home;
    private volatile Thread worker;
    private final Object gate = new Object();
    private final MacMicPolicy.Window window = new MacMicPolicy.Window();
    private FileDescriptor wakeWriter;  // guarded by gate

    static boolean supported(Device device) {
        return device == Device.PHONE || device == Device.MAC;
    }

    private static String preferenceKey(Context c) {
        return Device.current(c) == Device.MAC ? MAC_KEY : KEY;
    }

    static boolean optedIn(Context c) {
        return supported(Device.current(c))
                && c.getSharedPreferences("panel", 0).getBoolean(preferenceKey(c), false);
    }

    static boolean enabled(Context c) {
        return optedIn(c) &&
                c.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED;
    }

    static void toggle(Activity a, boolean on) {
        if (!supported(Device.current(a))) return;
        if (on && a.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            a.requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQUEST);
            return;
        }
        a.getSharedPreferences("panel", 0).edit().putBoolean(preferenceKey(a), on).apply();
        if (Device.current(a) == Device.PHONE) {
            prepare(a, a.getFilesDir());
        }
    }

    MicLink(MainActivity panel) {
        this.panel = panel;
        this.home = Kernel.home(panel);
    }

    // Create or remove the host FIFOs for both cold boot and live hot-plug/hot-unplug.
    static synchronized void prepare(Context c, File home) {
        if (!enabled(c)) {
            removePipes(home);
            return;
        }
        for (String name : new String[]{PCM, DEMAND}) {
            try {
                Os.mkfifo(new File(home, name).getPath(), 0600);
            } catch (ErrnoException e) {
                if (e.errno != OsConstants.EEXIST) {
                    Log.w("MicLink", "FIFO unavailable", e);
                    removePipes(home);
                    return;
                }
            }
        }
        if (!prepared(home)) removePipes(home);
    }

    private static synchronized void removePipesIfDisabled(Context c) {
        if (Device.current(c) == Device.PHONE && !enabled(c)) removePipes(c.getFilesDir());
    }

    private static synchronized void removePipes(File home) {
        for (String name : new String[]{PCM, DEMAND}) {
            String path = new File(home, name).getPath();
            try {
                StructStat st = Os.lstat(path);
                if (OsConstants.S_ISFIFO(st.st_mode) && st.st_uid == Os.getuid()) Os.remove(path);
            } catch (ErrnoException e) {
                if (e.errno != OsConstants.ENOENT) Log.w("MicLink", "Cannot remove microphone FIFO", e);
            }
        }
    }

    private static boolean privatePipe(StructStat st) {
        return OsConstants.S_ISFIFO(st.st_mode) && st.st_uid == Os.getuid() &&
                st.st_nlink == 1 && (st.st_mode & 07777) == 0600;
    }

    private static boolean prepared(File home) {
        try {
            return privatePipe(Os.lstat(new File(home, PCM).getPath())) &&
                    privatePipe(Os.lstat(new File(home, DEMAND).getPath()));
        } catch (ErrnoException e) {
            return false;
        }
    }

    static synchronized boolean available(Context c) {
        if (!supported(Device.current(c))) return false;
        File home = Kernel.home(c);
        if (!enabled(c)) {
            removePipes(home);
            return false;
        }
        if (Device.current(c) == Device.PHONE && !prepared(home)) prepare(c, home);
        return prepared(home);
    }

    void obscured() {
        synchronized (gate) {
            if (worker != null && enabled(panel) && home.equals(Kernel.home(panel))
                    && window.obscure(SystemClock.elapsedRealtime())) return;
            focus(false);
        }
    }

    void focus(boolean focused) {
        synchronized (gate) {
            focused = focused && enabled(panel) && home.equals(Kernel.home(panel));
            window.focus(focused);
            if (!focused) {
                Thread old = worker;
                worker = null;
                if (old != null) old.interrupt();
                // interrupt 不能保证唤醒 native poll。关闭写端让读端收到 POLLHUP。
                close(wakeWriter);
                wakeWriter = null;
            } else if (worker == null) {
                worker = new Thread(this::serve, "mic-link");
                worker.start();
            }
        }
    }

    private static void close(FileDescriptor fd) {
        if (fd != null) try { Os.close(fd); } catch (ErrnoException ignored) {}
    }

    private FileDescriptor pipe(String name) throws Exception {
        // 宿主侧不进入客体文件系统。保持读写端以便在音频服务重启时继续等待。
        File file = new File(home, name);
        FileDescriptor fd = Os.open(file.getPath(), OsConstants.O_RDWR | OsConstants.O_CLOEXEC |
                OsConstants.O_NOFOLLOW | OsConstants.O_NONBLOCK, 0);
        try {
            if (!privatePipe(Os.fstat(fd)))
                throw new IOException("Expected private microphone pipe");
            return fd;
        } catch (Exception e) {
            close(fd);
            throw e;
        }
    }

    private static StructPollfd readable(FileDescriptor fd) {
        StructPollfd p = new StructPollfd();
        p.fd = fd;
        p.events = (short) OsConstants.POLLIN;
        return p;
    }

    private static int read(FileDescriptor fd, byte[] demand) throws Exception {
        try { return Os.read(fd, demand, 0, demand.length); }
        catch (ErrnoException e) {
            if (e.errno != OsConstants.EAGAIN) throw e;
            return 0;
        }
    }

    // End a paused session atomically with respect to a concurrent resume.
    private boolean permitted(boolean idle) {
        synchronized (gate) {
            if (worker != Thread.currentThread()) return false;
            if (idle) window.idle();
            if (window.allowed(SystemClock.elapsedRealtime())) return true;
            focus(false);
            return false;
        }
    }

    private synchronized void serve() {
        Thread current = Thread.currentThread();
        try {
            while (worker == current) {
                try {
                    serveDemand();
                    return;
                } catch (InterruptedException e) {
                    break;
                } catch (Exception e) {
                    if (!permitted(true) || !available(panel)) break;
                    Log.w("MicLink", "Input unavailable, waiting for fresh demand: "
                            + e.getClass().getSimpleName());
                }
                try { Thread.sleep(1000); } catch (InterruptedException e) { break; }
            }
        } finally {
            synchronized (gate) {
                if (worker == current) {
                    window.focus(false);
                    worker = null;
                }
            }
        }
    }

    // 游戏会把自身音效从扬声器播出，不加回声消除时麦克风会把它一起录回客体。
    // 平台不支持或创建失败时静默降级为无消除的原始录音。
    private static AcousticEchoCanceler echoCanceller(AudioRecord recorder) {
        if (!AcousticEchoCanceler.isAvailable()) return null;
        AcousticEchoCanceler echo = null;
        try {
            echo = AcousticEchoCanceler.create(recorder.getAudioSessionId());
            if (echo != null && echo.setEnabled(true) == AudioEffect.SUCCESS) return echo;
        } catch (RuntimeException e) {
            Log.w("MicLink", "Echo canceller unavailable", e);
        }
        if (echo != null) echo.release();
        return null;
    }

    static MacMicPolicy.Mode inputMode(Context context) {
        if (android.os.Build.VERSION.SDK_INT < 31 || Device.current(context) != Device.MAC)
            return MacMicPolicy.Mode.SYSTEM;
        android.content.SharedPreferences prefs = context.getSharedPreferences("panel", 0);
        return MacMicPolicy.load(prefs.getString(INPUT_MODE, null), prefs.getBoolean("macHeadsetMicrophone", false));
    }

    // A2DP alone cannot carry speech. Keep the current headset if more than one is present.
    private static AudioDeviceInfo headset(AudioManager audio, int current) {
        AudioDeviceInfo first = null;
        for (AudioDeviceInfo d : audio.getAvailableCommunicationDevices()) {
            if (d.getType() != AudioDeviceInfo.TYPE_BLUETOOTH_SCO
                    && d.getType() != AudioDeviceInfo.TYPE_BLE_HEADSET) continue;
            if (d.getId() == current) return d;
            if (first == null) first = d;
        }
        return first;
    }

    // The guest HAL and both pipes stay live across Android recorder changes.
    private final class Capture {
        final AudioManager audio = panel.getSystemService(AudioManager.class);
        int target = MacMicPolicy.SILENT;
        AudioDeviceInfo output;
        long deadline;
        AudioRecord recorder;
        AcousticEchoCanceler echo;
        boolean verified, warming;
        long nextReadyCheck;
        Boolean silenced;

        void select(int wanted, AudioDeviceInfo device) throws IOException {
            // The built-in recorder can keep delivering samples while SCO connects.
            // Never open two Android recorders, or fall back in headset-only mode.
            if (target == MacMicPolicy.BUILTIN && verified && wanted > 0) {
                warming = true;
                nextReadyCheck = 0;
            } else {
                release();
            }
            target = wanted;
            if (wanted > 0) {
                if (device == null || !audio.setCommunicationDevice(device))
                    throw new IOException("Headset request rejected");
                output = device;
                deadline = SystemClock.elapsedRealtime() + 5000;
            }
        }

        boolean ready(long now) throws IOException {
            if (output == null) return true;
            if (now < nextReadyCheck) return false;
            nextReadyCheck = now + 30;
            AudioDeviceInfo current = audio.getCommunicationDevice();
            if (current != null && current.getId() == target) return true;
            if (now >= deadline) throw new IOException("Headset timeout");
            return false;
        }

        void start() throws IOException {
            if (warming) closeRecorder();
            int min = AudioRecord.getMinBufferSize(48000, AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT);
            int source = output != null ? MediaRecorder.AudioSource.VOICE_COMMUNICATION
                    : MediaRecorder.AudioSource.VOICE_RECOGNITION;
            recorder = new AudioRecord(source, 48000, AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT, Math.max(min, 7680));
            if (target == MacMicPolicy.BUILTIN) {
                for (AudioDeviceInfo d : audio.getDevices(AudioManager.GET_DEVICES_INPUTS)) {
                    if (d.getType() == AudioDeviceInfo.TYPE_BUILTIN_MIC) {
                        recorder.setPreferredDevice(d);
                        break;
                    }
                }
            }
            if (!permitted(false) || !enabled(panel)) throw new IOException("Input stopped");
            recorder.startRecording();
            if (recorder.getRecordingState() != AudioRecord.RECORDSTATE_RECORDING)
                throw new IOException("AudioRecord did not start");
            if (output == null) echo = echoCanceller(recorder);
            deadline = SystemClock.elapsedRealtime() + 1000;
        }

        void checkSilence() {
            if (recorder == null || android.os.Build.VERSION.SDK_INT < 29) return;
            android.media.AudioRecordingConfiguration c = recorder.getActiveRecordingConfiguration();
            if (c != null && (silenced == null || silenced != c.isClientSilenced())) {
                silenced = c.isClientSilenced();
                Log.d("MicLink", "Android capture silenced=" + silenced);
            }
        }

        int samples(short[] buffer) throws IOException {
            int n = recorder.read(buffer, 0, buffer.length, AudioRecord.READ_NON_BLOCKING);
            if (n < 0) throw new IOException("AudioRecord read failed: " + n);
            if (n == 0) {
                if (target > 0 && SystemClock.elapsedRealtime() >= deadline)
                    throw new IOException("Headset stopped delivering audio");
                return 0;
            }
            // Discard buffers from a fallback device until the requested input is confirmed.
            if (target != MacMicPolicy.SYSTEM || !verified) {
                AudioDeviceInfo input = recorder.getRoutedDevice();
                int expected = warming || output == null ? AudioDeviceInfo.TYPE_BUILTIN_MIC : output.getType();
                if (target != MacMicPolicy.SYSTEM &&
                        (input == null || !input.isSource() || input.getType() != expected)) {
                    if ((warming || !verified) && SystemClock.elapsedRealtime() < deadline) return 0;
                    throw new IOException("Input route changed");
                }
                if (!verified && input != null) Log.d("MicLink", "Recording input type=" + input.getType());
                verified = true;
                if (target > 0 && !warming) deadline = SystemClock.elapsedRealtime() + 1000;
            }
            return n;
        }

        void closeRecorder() {
            if (echo != null) echo.release();
            echo = null;
            if (recorder != null) recorder.release();
            recorder = null;
            verified = warming = false;
            silenced = null;
        }

        void release() {
            closeRecorder();
            nextReadyCheck = 0;
            target = MacMicPolicy.SILENT;
            if (output != null) {
                output = null;
                audio.clearCommunicationDevice();
                Log.d("MicLink", "Released headset route");
            }
        }
    }

    private void serveDemand() throws Exception {
        FileDescriptor demand = null, pcm = null;
        Capture capture = new Capture();
        // read_mac_input normalizes PCM16 to Float32 without the phone's input gain.
        final int divisor = Device.current(panel) == Device.MAC ? 1 : 8;
        MacMicPolicy.Mode mode = inputMode(panel);
        MacMicPolicy policy = new MacMicPolicy(mode);
        FileDescriptor[] wake;
        synchronized (gate) {
            if (worker != Thread.currentThread()) return;
            wake = Os.pipe();
            wakeWriter = wake[1];
        }
        try {
            demand = pipe(DEMAND);
            StructPollfd[] wait = {readable(demand), readable(wake[0])};
            byte[] requests = new byte[65536];
            read(demand, requests); // 丢弃切到后台期间积累的请求。
            short[] samples = new short[480];
            int lead = samples.length * 4;
            byte[] data = new byte[lead * 2];
            int fade = 0;
            long last = 0, nextCheck = 0, nextRouteCheck = 0, lastWrite = 0;
            while (worker == Thread.currentThread()) {
                if (last == 0) {
                    // 空闲时只等待请求或失焦。
                    Os.poll(wait, -1);
                    if (worker != Thread.currentThread() || wait[1].revents != 0) return;
                    if ((wait[0].revents & OsConstants.POLLIN) == 0) throw new IOException("Mic poll failed");
                }
                long now = SystemClock.elapsedRealtime();
                if (read(demand, requests) > 0) last = now;
                if (last == 0 || now - last > MacMicPolicy.Window.IDLE_MS) {
                    if (!permitted(true)) return;
                    last = nextRouteCheck = lastWrite = 0;
                    policy.idle();
                    capture.release();
                    close(pcm);
                    pcm = null;
                    continue;
                }
                if (now >= nextCheck) {
                    if (!permitted(false) || !enabled(panel)) return;
                    nextCheck = now + 100;
                }
                int n;
                try {
                    // Only inspect communication ports during active input. This also
                    // catches reconnects while the guest keeps one recording open.
                    if (now >= nextRouteCheck) {
                        capture.checkSilence();
                        AudioDeviceInfo d = mode == MacMicPolicy.Mode.SYSTEM ? null
                                : headset(capture.audio, capture.target);
                        int wanted = policy.target(d == null ? 0 : d.getId());
                        nextRouteCheck = now + 250;
                        if (wanted != capture.target) {
                            capture.select(wanted, d);
                        }
                    }
                    if (capture.target == MacMicPolicy.SILENT) {
                        Thread.sleep(30);
                        continue;
                    }
                    if (capture.recorder == null || capture.warming) {
                        if (capture.ready(now)) {
                            capture.start();
                            fade = 0;
                            if (pcm == null) pcm = pipe(PCM);
                            read(pcm, requests); // drain the previous route before forwarding
                            continue;
                        }
                        if (capture.recorder == null) {
                            Thread.sleep(30);
                            continue;
                        }
                    }
                    n = capture.samples(samples);
                } catch (IOException | IllegalStateException | IllegalArgumentException e) {
                    if (capture.target <= 0 || worker != Thread.currentThread()) throw e;
                    Log.w("MicLink", "Headset input unavailable: " + e.getClass().getSimpleName());
                    policy.failed(capture.target);
                    capture.release();
                    nextRouteCheck = 0;
                    continue;
                }
                if (worker != Thread.currentThread()) return;
                if (n == 0) {
                    Thread.sleep(5);
                    continue;
                }
                // 首批有效数据与 10 ms 静音一起写入，避免设备预热时提前耗尽缓冲。
                // 前 48 帧淡入。前半段始终留空，后半段只写本次采集到的帧。
                for (int i = 0; i < n; i++) {
                    int v = samples[i] / divisor;
                    if (fade + i < 48) v = v * (fade + i) / 48;
                    int offset = lead + 4 * i;
                    data[offset] = data[offset + 2] = (byte)v;
                    data[offset + 1] = data[offset + 3] = (byte)(v >> 8);
                }
                // Serialize only the nonblocking write with lifecycle changes.
                synchronized (gate) {
                    if (worker != Thread.currentThread()) return;
                    if (!window.allowed(SystemClock.elapsedRealtime())) {
                        focus(false);
                        return;
                    }
                    try {
                        int prefix = fade == 0 ? lead : 0;
                        Os.write(pcm, data, lead - prefix, prefix + n * 4);
                        long sent = SystemClock.elapsedRealtime();
                        window.wrote(sent);
                        if (lastWrite != 0 && sent - lastWrite > 80)
                            Log.d("MicLink", "PCM write interval ms=" + (sent - lastWrite));
                        lastWrite = sent;
                        fade = Math.min(48, fade + n);
                    }
                    catch (ErrnoException e) { if (e.errno != OsConstants.EAGAIN) throw e; }
                }
            }
        } finally {
            synchronized (gate) {
                // 失焦时写端可能已经关闭。
                close(wakeWriter);
                wakeWriter = null;
            }
            close(wake[0]);
            close(pcm);
            close(demand);
            capture.release();
            removePipesIfDisabled(panel);
        }
    }
}
