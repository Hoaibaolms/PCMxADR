package com.genymobile.scrcpy.wrappers;

import android.view.InputEvent;

public final class InputManager {
    public native boolean injectInputEvent(InputEvent event, int mode);
}
