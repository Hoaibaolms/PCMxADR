"""Holding the phone sideways while it is mirrored, over ``adb shell`` without root."""

from __future__ import annotations

# Reads "on" and "off" from the PC. Android has no way to turn every app that ends by itself, so the phone's own
# rotation settings are changed and their old values kept in a file. They are put back on "off" and when the PC side
# is gone, however it went: closing the app or pulling the cable ends the input, and the hang-up signal is ignored to
# get that far. A phone switched off in the middle is put right the next time it is mirrored; "if_no_auto_rotation"
# (Android 13) lets its owner do so before that, with the phone's own auto-rotate button.
# The lock makes a new mirror wait until the one before it has put everything back.
LANDSCAPE_SCRIPT = (
    "exec 2>/dev/null; trap '' HUP PIPE; kept=/data/local/tmp/pcm-bs5-rotation; "
    # Android 10 and 11 have the second name; without either the phone only turns the apps that agree to it.
    "fix() { cmd window fixed-to-user-rotation $1 || cmd window set-fix-to-user-rotation $1; }; "
    "put() { if [ $2 = null ]; then settings delete system $1; else settings put system $1 $2; fi; }; "
    "hold() { if [ ! -s $kept ]; then was=$(cmd window fixed-to-user-rotation); "
    "case $was in enabled|default|enabled_if_no_auto_rotation) ;; *) was=disabled;; esac; "
    'echo "$was $(settings get system accelerometer_rotation) $(settings get system user_rotation)" > $kept; fi; '
    "put accelerometer_rotation 0; put user_rotation 1; fix enabled_if_no_auto_rotation || fix enabled; "
    'echo "held sideways, was: $(cat $kept)"; }; '
    "let_go() { if [ -s $kept ]; then read was auto turn < $kept; "
    "fix $was; put user_rotation $turn; put accelerometer_rotation $auto; rm $kept; echo let go; fi; }; "
    "{ flock 9; let_go; while read want; do case $want in on) hold;; off) let_go;; esac; done; let_go; } 9> $kept.lock"
)
