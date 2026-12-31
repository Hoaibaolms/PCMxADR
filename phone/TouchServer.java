package pcm.bs5;

import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.os.Process;
import android.os.SystemClock;
import android.view.InputDevice;
import android.view.MotionEvent;

import com.genymobile.scrcpy.Server;
import com.genymobile.scrcpy.util.Ln;
import com.genymobile.scrcpy.wrappers.ServiceManager;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.util.Arrays;

/**
 * Puts the PC's touches on the phone's screen, over a socket of its own.
 *
 * It shares one process with scrcpy's control server, which keeps the keys, text and screen power. scrcpy
 * injects every move it receives, so moves that pile up while the phone is busy are played back late. Here
 * everything that has arrived is read at once, and of the moves waiting in a row only the newest is injected.
 *
 * Messages are 16 bytes, big-endian: action (1 byte), 3 unused bytes, finger id, x, y (floats). A PING answers with
 * its id, the events injected and the moves skipped so far, and the longest injection since the last PING
 * in microseconds.
 */
public final class TouchServer {
    private static final int DOWN = 0;
    private static final int UP = 1;
    private static final int MOVE = 2;
    private static final int PING = 3;
    private static final int MESSAGE_BYTES = 16;
    private static final int MAX_FINGERS = 10;

    private final LocalServerSocket listener;
    private final MotionEvent.PointerProperties[] properties = new MotionEvent.PointerProperties[MAX_FINGERS];
    private final MotionEvent.PointerCoords[] coords = new MotionEvent.PointerCoords[MAX_FINGERS];
    private final int[] ids = new int[MAX_FINGERS];
    private final boolean[] moved = new boolean[MAX_FINGERS];
    private int fingers;
    private boolean anyMoved;
    private boolean closed;
    private long gestureStart;
    private int injected;
    private int skipped;
    private long longestNs;

    private TouchServer(String socketName) throws IOException {
        listener = new LocalServerSocket(socketName);
        for (int i = 0; i < MAX_FINGERS; i++) {
            properties[i] = new MotionEvent.PointerProperties();
            properties[i].toolType = MotionEvent.TOOL_TYPE_FINGER;
            coords[i] = new MotionEvent.PointerCoords();
        }
    }

    /** Arguments: the name of the touch socket, then those of scrcpy's server. */
    public static void main(String... args) throws IOException {
        // scrcpy deletes the first jar of the class path once it runs; this one is the second.
        new File(System.getProperty("java.class.path").split(File.pathSeparator)[1]).delete();
        final TouchServer touch = new TouchServer(args[0]);
        new Thread("touch") {
            @Override
            public void run() {
                touch.serve();
            }
        }.start();
        // scrcpy ends the process when the PC hangs up, maybe before the thread above has noticed.
        Runtime.getRuntime().addShutdownHook(new Thread("touch-lift") {
            @Override
            public void run() {
                touch.liftAll();
            }
        });
        Server.main(Arrays.copyOfRange(args, 1, args.length));
    }

    private void serve() {
        try {
            // As urgent as Android's own touch threads, so a busy game does not hold up the injection.
            Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_DISPLAY);
        } catch (RuntimeException e) {
            Ln.w("Touch thread keeps its normal priority: " + e);
        }
        try (LocalSocket socket = listener.accept()) {
            listener.close();
            socket.getOutputStream().write(0); // adb accepts the PC even when nobody listens here
            receive(socket);
        } catch (IOException e) {
            Ln.i("Touch link closed: " + e);
        } catch (RuntimeException e) {
            Ln.e("Touch link failed", e);
        } finally {
            liftAll(); // the PC is gone, maybe with fingers still down
        }
    }

    private void receive(LocalSocket socket) throws IOException {
        InputStream in = socket.getInputStream();
        byte[] data = new byte[1024 * MESSAGE_BYTES];
        ByteBuffer messages = ByteBuffer.wrap(data);
        int filled = 0;
        int count;
        while ((count = in.read(data, filled, data.length - filled)) > 0) {
            filled += count;
            int at = 0;
            for (; filled - at >= MESSAGE_BYTES; at += MESSAGE_BYTES) {
                int id = messages.getInt(at + 4);
                if (data[at] == PING) {
                    socket.getOutputStream().write(pong(id));
                } else {
                    touch(data[at], id, messages.getFloat(at + 8), messages.getFloat(at + 12));
                }
            }
            injectMoves();
            filled -= at;
            System.arraycopy(data, at, data, 0, filled);
        }
    }

    private synchronized byte[] pong(int id) {
        injectMoves();
        byte[] answer = ByteBuffer.allocate(MESSAGE_BYTES)
                .putInt(id).putInt(injected).putInt(skipped).putInt((int) (longestNs / 1000)).array();
        longestNs = 0;
        return answer;
    }

    private synchronized void touch(int action, int id, float x, float y) {
        int index = 0;
        while (index < fingers && ids[index] != id) {
            index++;
        }
        boolean isNew = index == fingers;
        if (closed || (isNew && (action != DOWN || fingers == MAX_FINGERS))) {
            return;
        }
        if (action == UP || isNew) {
            injectMoves(); // the order of touching, moving and lifting stays as it was sent
        }
        if (isNew) {
            ids[index] = id;
            properties[index].id = unusedPointerId();
            fingers++;
        }
        coords[index].x = x;
        coords[index].y = y;
        coords[index].pressure = action == UP ? 0 : 1;
        if (isNew) {
            inject(fingers == 1 ? MotionEvent.ACTION_DOWN : MotionEvent.ACTION_POINTER_DOWN, index);
        } else if (action == UP) {
            lift(index);
        } else {
            if (moved[index]) {
                skipped++;
            }
            moved[index] = true;
            anyMoved = true;
        }
    }

    private synchronized void injectMoves() {
        if (anyMoved) {
            anyMoved = false;
            Arrays.fill(moved, false);
            inject(MotionEvent.ACTION_MOVE, 0);
        }
    }

    private synchronized void liftAll() {
        injectMoves();
        closed = true;
        while (fingers > 0) {
            coords[fingers - 1].pressure = 0;
            lift(fingers - 1);
        }
    }

    private void lift(int index) {
        inject(fingers == 1 ? MotionEvent.ACTION_UP : MotionEvent.ACTION_POINTER_UP, index);
        fingers--;
        // Close the gap; the lifted finger's objects go to the end for the next one.
        MotionEvent.PointerProperties property = properties[index];
        MotionEvent.PointerCoords coord = coords[index];
        for (int i = index; i < fingers; i++) {
            ids[i] = ids[i + 1];
            properties[i] = properties[i + 1];
            coords[i] = coords[i + 1];
        }
        properties[fingers] = property;
        coords[fingers] = coord;
    }

    private int unusedPointerId() {
        int used = 0;
        for (int i = 0; i < fingers; i++) {
            used |= 1 << properties[i].id;
        }
        return Integer.numberOfTrailingZeros(~used);
    }

    private void inject(int action, int index) {
        long now = SystemClock.uptimeMillis();
        if (action == MotionEvent.ACTION_DOWN) {
            gestureStart = now;
        }
        MotionEvent event = MotionEvent.obtain(gestureStart, now, action | index << MotionEvent.ACTION_POINTER_INDEX_SHIFT,
                fingers, properties, coords, 0, 0, 1f, 1f, 0, 0, InputDevice.SOURCE_TOUCHSCREEN, 0);
        long start = System.nanoTime();
        ServiceManager.getInputManager().injectInputEvent(event, 0); // 0: do not wait for the app to handle it
        longestNs = Math.max(longestNs, System.nanoTime() - start);
        event.recycle();
        injected++;
    }
}
