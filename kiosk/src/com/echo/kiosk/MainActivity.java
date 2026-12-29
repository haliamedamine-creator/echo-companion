package com.echo.kiosk;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.view.View;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.WebSettings;
import android.webkit.WebView;

/**
 * Echo Kiosk - a tiny fullscreen WebView shell for the Echo Companion UI.
 *
 * Loads http://127.0.0.1:8080 with no browser chrome (no URL bar, no status bar,
 * no navigation bar), keeps the screen on, and retries the URL every 1.5 s while
 * the companion server is not reachable yet. Back sends the app to the background
 * instead of closing it, so the page (and its WebSocket) stays alive and a later
 * launch from the home-screen shortcut resumes instantly.
 */
public class MainActivity extends Activity implements Runnable {
    private static final String URL = "http://127.0.0.1:8080";
    private static final long RETRY_MS = 1500L;

    private WebView web;
    private boolean loadFailed = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        requestWindowFeature(Window.FEATURE_NO_TITLE);
        getWindow().setFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON,
                WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN);
        getWindow().setStatusBarColor(Color.BLACK);
        getWindow().setNavigationBarColor(Color.BLACK);

        web = new WebView(this);
        web.setBackgroundColor(Color.BLACK);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        web.setWebViewClient(new EchoWebClient(this));
        setContentView(web);
        hideSystemBars();
        web.loadUrl(URL);
    }

    /** Called by EchoWebClient when the page finished loading. */
    public void onPageLoaded() {
        loadFailed = false;
        hideSystemBars();
    }

    /** Called by EchoWebClient on a main-frame error: retry the URL shortly. */
    public void scheduleReload() {
        if (loadFailed) {
            return;
        }
        loadFailed = true;
        if (web != null) {
            web.postDelayed(this, RETRY_MS);
        }
    }

    /** Runnable: retry loading the UI (server may still be starting). */
    @Override
    public void run() {
        loadFailed = false;
        if (web != null) {
            web.loadUrl(URL);
        }
    }

    private void hideSystemBars() {
        Window window = getWindow();
        if (Build.VERSION.SDK_INT >= 30) {
            window.setDecorFitsSystemWindows(false);
            WindowInsetsController c = window.getInsetsController();
            if (c != null) {
                c.hide(WindowInsets.Type.statusBars() | WindowInsets.Type.navigationBars());
                c.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
            }
        }
        View decor = window.getDecorView();
        decor.setSystemUiVisibility(
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                        | View.SYSTEM_UI_FLAG_FULLSCREEN
                        | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                        | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                        | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                        | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION);
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            hideSystemBars();
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        hideSystemBars();
        if (web != null && loadFailed) {
            web.loadUrl(URL);
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        hideSystemBars();
        if (web != null) {
            web.onResume();
        }
    }

    @Override
    protected void onPause() {
        if (web != null) {
            web.onPause();
        }
        super.onPause();
    }

    @Override
    public void onBackPressed() {
        // kiosk behaviour: never leave the eyes page - just go to the home screen
        moveTaskToBack(true);
    }
}
