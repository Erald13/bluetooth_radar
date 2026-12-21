package org.btradar;

import android.bluetooth.le.ScanCallback;
import android.bluetooth.le.ScanResult;

import java.util.List;

/**
 * Concrete ScanCallback that forwards every event to a BleListener
 * (which is implemented in Python, see src/ble/scanner.py).
 */
public class BleScanCallback extends ScanCallback {

    private final BleListener listener;

    public BleScanCallback(BleListener listener) {
        this.listener = listener;
    }

    @Override
    public void onScanResult(int callbackType, ScanResult result) {
        if (listener != null && result != null) {
            listener.onResult(result);
        }
    }

    @Override
    public void onBatchScanResults(List<ScanResult> results) {
        if (listener == null || results == null) {
            return;
        }
        for (ScanResult r : results) {
            listener.onResult(r);
        }
    }

    @Override
    public void onScanFailed(int errorCode) {
        if (listener != null) {
            listener.onFailed(errorCode);
        }
    }
}
