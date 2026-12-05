package com.cdnshop.app;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Bundle;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.Toast;

/** اپ فروشگاه: وب‌اپ سرور (/app) را باز می‌کند؛ آپلود رسید، دانلود و لینک‌های بیرونی پشتیبانی می‌شوند. */
public class MainActivity extends Activity {

    private static final int PICK = 41;
    private WebView web;
    private ValueCallback<Uri[]> pending;
    private String base;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        System.setProperty("java.net.preferIPv4Stack", "true");
        SharedPreferences prefs = getSharedPreferences("shop", MODE_PRIVATE);
        base = prefs.getString("base", getString(R.string.base_url)).trim();

        web = new WebView(this);
        web.setBackgroundColor(0xFF0B1020);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                return route(r.getUrl());
            }

            @Override
            @SuppressWarnings("deprecation")
            public boolean shouldOverrideUrlLoading(WebView v, String url) {
                return route(Uri.parse(url));
            }

            @Override
            public void onReceivedError(WebView v, int code, String desc, String url) {
                if (url != null && url.startsWith(base)) {
                    v.loadData("<html dir=rtl><body style='background:#0b1020;color:#e8ecff;font-family:sans-serif;"
                            + "text-align:center;padding-top:40vh'>اتصال برقرار نشد<br><br>"
                            + "<a style='color:#9ec1ff' href='" + base + "/app'>تلاش دوباره</a></body></html>",
                            "text/html; charset=utf-8", "utf-8");
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams p) {
                if (pending != null) pending.onReceiveValue(null);
                pending = cb;
                Intent i = new Intent(Intent.ACTION_GET_CONTENT);
                i.addCategory(Intent.CATEGORY_OPENABLE);
                i.setType("image/*");
                try {
                    startActivityForResult(Intent.createChooser(i, "انتخاب عکس رسید"), PICK);
                } catch (Exception e) {
                    pending = null;
                    return false;
                }
                return true;
            }
        });
        web.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String ua, String cd, String mime, long len) {
                if (url.startsWith("blob:") || url.startsWith("data:")) {
                    Toast.makeText(MainActivity.this, "دانلود از داخل اپ پشتیبانی نمی‌شود", Toast.LENGTH_SHORT).show();
                    return;
                }
                open(Uri.parse(url));
            }
        });
        web.setOverScrollMode(View.OVER_SCROLL_NEVER);
        setContentView(web);

        if (base.isEmpty()) askBase(prefs);
        else web.loadUrl(base + "/app");
    }

    private boolean route(Uri u) {
        String url = u.toString();
        if (!base.isEmpty() && url.startsWith(base) && !url.contains("/apk") && !url.contains(".csv")) return false;
        open(u);
        return true;
    }

    private void open(Uri u) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, u));
        } catch (Exception e) {
            Toast.makeText(this, "برنامه‌ای برای باز کردن لینک نیست", Toast.LENGTH_SHORT).show();
        }
    }

    private void askBase(final SharedPreferences prefs) {
        final EditText in = new EditText(this);
        in.setHint("https://shop.example.com");
        new AlertDialog.Builder(this)
                .setTitle("آدرس سرور فروشگاه")
                .setView(in)
                .setCancelable(false)
                .setPositiveButton("ادامه", new android.content.DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(android.content.DialogInterface d, int w) {
                        String b = in.getText().toString().trim().replaceAll("/+$", "");
                        if (!b.startsWith("http")) b = "https://" + b;
                        base = b;
                        prefs.edit().putString("base", b).apply();
                        web.loadUrl(base + "/app");
                    }
                }).show();
    }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        if (req == PICK && pending != null) {
            Uri[] r = null;
            if (res == RESULT_OK && data != null && data.getData() != null) r = new Uri[]{data.getData()};
            pending.onReceiveValue(r);
            pending = null;
            return;
        }
        super.onActivityResult(req, res, data);
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }
}
