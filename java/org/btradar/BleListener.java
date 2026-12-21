package org.btradar;

import android.bluetooth.le.ScanResult;

/**
 * Plain Java interface implemented from Python through pyjnius
 * (PythonJavaClass can implement interfaces, but not abstract classes
 * such as android.bluetooth.le.ScanCallback).
 */
public interface BleListener {
    void onResult(ScanResult result);

    void onFailed(int errorCode);
}
