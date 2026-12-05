import java.time.LocalDate
import java.time.ZoneId

plugins {
    id("com.android.application")
}

// 버전의 단일 기준은 저장소 루트의 VERSION 파일(X.Y.Z)이다.
val appVersion: String = rootDir.resolve("../VERSION").readText().trim()
val versionParts = Regex("""^(\d+)\.(\d+)\.(\d+)$""").matchEntire(appVersion)?.groupValues?.drop(1)?.map { it.toInt() }
    ?: error("VERSION 형식은 X.Y.Z여야 합니다: '$appVersion'")
require(versionParts[1] < 100 && versionParts[2] < 100) { "VERSION의 부(minor)·수(patch)는 0~99여야 합니다: $appVersion" }
// 0.1.0 → 100, 1.2.3 → 10203. 버전이 오르면 항상 커진다.
val appVersionCode = versionParts[0] * 10_000 + versionParts[1] * 100 + versionParts[2]
// 빌드 일자(한국 시각, YYYY-MM-DD)
val buildDate: String = LocalDate.now(ZoneId.of("Asia/Seoul")).toString()

android {
    namespace = "com.homecam.cam"
    compileSdk = 37

    defaultConfig {
        applicationId = "com.homecam.cam"
        minSdk = 29
        // targetSdk 33으로 둔다. 공기계(Galaxy S21 Ultra, Android 14)에서도 그대로 돈다. 34로 올리면 Android 14의 포그라운드 서비스·백그라운드 시작 규칙을 다시 확인해야 한다.
        targetSdk = 33
        versionCode = appVersionCode
        versionName = appVersion
        buildConfigField("String", "BUILD_DATE", "\"$buildDate\"")
        // 공기계는 arm64 하나뿐이다. WebRTC 네이티브 라이브러리 크기를 줄인다.
        ndk { abiFilters += "arm64-v8a" }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    buildFeatures {
        buildConfig = true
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
