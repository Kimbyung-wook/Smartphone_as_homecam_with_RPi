plugins {
    id("com.android.application")
}

android {
    namespace = "com.homecam.cam"
    compileSdk = 37

    defaultConfig {
        applicationId = "com.homecam.cam"
        minSdk = 29
        // 공기계(Galaxy S20 Ultra)의 마지막 OS가 Android 13이므로 13 기준으로 맞춘다.
        targetSdk = 33
        versionCode = 1
        versionName = "0.1"
        // 공기계는 arm64 하나뿐이다. WebRTC 네이티브 라이브러리 크기를 줄인다.
        ndk { abiFilters += "arm64-v8a" }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    testOptions {
        // 순수 로직 단위 시험에서 android.util.Log 같은 호출이 예외를 내지 않게 한다.
        unitTests.isReturnDefaultValues = true
    }
}

dependencies {
    // 앱 내장 WebRTC(VIEW-08). Google libwebrtc의 Maven 배포판.
    implementation("io.getstream:stream-webrtc-android:1.3.10")

    testImplementation("junit:junit:4.13.2")
    // 단위 시험은 JVM에서 돌므로 android.jar의 org.json 대신 실제 구현을 쓴다.
    testImplementation("org.json:json:20250517")
}
