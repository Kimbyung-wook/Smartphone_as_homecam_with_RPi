package com.homecam.dualtest

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView

/** 시험 시작/중지와 현재 상태만 보여주는 최소 화면. */
class MainActivity : Activity() {

    private val handler = Handler(Looper.getMainLooper())
    private lateinit var statusView: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val minutes = EditText(this).apply {
            setText("60")
            inputType = InputType.TYPE_CLASS_NUMBER
            hint = "시험 시간(분)"
        }
        statusView = TextView(this).apply { textSize = 16f }
        val start = Button(this).apply {
            text = "시작"
            setOnClickListener {
                if (!hasPermissions()) {
                    requestPermissions(PERMISSIONS, 1)
                    return@setOnClickListener
                }
                startForegroundService(Intent(this@MainActivity, DualEncodeService::class.java)
                    .setAction(DualEncodeService.ACTION_START)
                    .putExtra(DualEncodeService.EXTRA_MINUTES, minutes.text.toString().toIntOrNull() ?: 60))
            }
        }
        val stop = Button(this).apply {
            text = "중지"
            setOnClickListener {
                startService(Intent(this@MainActivity, DualEncodeService::class.java)
                    .setAction(DualEncodeService.ACTION_STOP))
            }
        }
        setContentView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(48, 48, 48, 48)
            addView(TextView(this@MainActivity).apply { text = "시작한 뒤 화면을 꺼도 계속 녹화됩니다." })
            addView(minutes)
            addView(start)
            addView(stop)
            addView(statusView)
        })
        if (!hasPermissions()) requestPermissions(PERMISSIONS, 1)
    }

    override fun onResume() {
        super.onResume()
        tick()
    }

    override fun onPause() {
        handler.removeCallbacksAndMessages(null)
        super.onPause()
    }

    private fun tick() {
        statusView.text = DualEncodeService.status
        handler.postDelayed(::tick, 1_000)
    }

    private fun hasPermissions() = PERMISSIONS.all {
        it == Manifest.permission.POST_NOTIFICATIONS ||
            checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED
    }

    companion object {
        private val PERMISSIONS = arrayOf(
            Manifest.permission.CAMERA,
            Manifest.permission.RECORD_AUDIO,
            Manifest.permission.POST_NOTIFICATIONS,
        )
    }
}
