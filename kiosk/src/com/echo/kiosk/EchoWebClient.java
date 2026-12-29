package com.echo.kiosk;

import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/** WebViewClient for Echo Kiosk: reports page load / main-frame errors back to the activity. */
public class EchoWebClient extends WebViewClient {
    private final MainActivity activity;

    public EchoWebClient(MainActivity activity) {
        this.activity = activity;
    }

    @Override
    public void onPageFinished(WebView view, String url) {
        activity.onPageLoaded();
    }

    @Override
    public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
        if (request != null && request.isForMainFrame()) {
            activity.scheduleReload();
        }
    }

    @SuppressWarnings("deprecation")
    @Override
    public void onReceivedError(WebView view, int errorCode, String description, String failingUrl) {
        activity.scheduleReload();
    }
}
