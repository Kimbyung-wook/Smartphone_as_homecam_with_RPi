import java.security.MessageDigest
import java.time.LocalDate
import java.time.ZoneId
import java.util.Properties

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

// 서명 키 고정(앱 업데이트 IFC-12). 키가 바뀌면 공기계에서 앱을 지우고 다시 깔아야 하고, 앱 저장소의 녹화가 지워진다.
// 키 파일 경로와 비밀번호는 저장소 밖에 둔다: android-app/local.properties(커밋 안 됨) 또는 ~/.gradle/gradle.properties
//   homecam.signing.storeFile, homecam.signing.storePassword, homecam.signing.keyAlias, homecam.signing.keyPassword
// 값이 없거나 파일이 없으면 빌드를 멈춘다. 다른 키로 조용히 서명하면 업데이트가 안 되고, 다시 깔면 녹화가 지워지기 때문이다.
val localProps = Properties().apply {
    rootDir.resolve("local.properties").takeIf { it.exists() }?.reader(Charsets.UTF_8)?.use { load(it) }
}
fun signingProp(name: String): String? =
    localProps.getProperty("homecam.signing.$name") ?: providers.gradleProperty("homecam.signing.$name").orNull
val pinnedKeyFile: File = signingProp("storeFile")?.let { file(it) }
    ?: error("서명 키 설정이 없습니다: local.properties나 ~/.gradle/gradle.properties에 homecam.signing.* 값을 넣으세요(README '서명 키')")
require(pinnedKeyFile.exists()) { "서명 키 파일이 없습니다: homecam.signing.storeFile 설정을 확인하세요" }

android {
    namespace = "com.homecam.cam"
    compileSdk = 37

    defaultConfig {
        applicationId = "com.homecam.cam"
        minSdk = 28
        // targetSdk 33으로 둔다. 공기계(Galaxy S21 Ultra, Android 14)에서도 그대로 돈다. 34로 올리면 Android 14의 포그라운드 서비스·백그라운드 시작 규칙을 다시 확인해야 한다.
        targetSdk = 33
        versionCode = appVersionCode
        versionName = appVersion
        buildConfigField("String", "BUILD_DATE", "\"$buildDate\"")
        // 공기계는 arm64 하나뿐이다. WebRTC 네이티브 라이브러리 크기를 줄인다.
        ndk { abiFilters += "arm64-v8a" }
    }

    signingConfigs {
        create("homecam") {
            storeFile = pinnedKeyFile
            storePassword = signingProp("storePassword") ?: error("homecam.signing.storePassword가 없습니다")
            keyAlias = signingProp("keyAlias") ?: error("homecam.signing.keyAlias가 없습니다")
            keyPassword = signingProp("keyPassword") ?: error("homecam.signing.keyPassword가 없습니다")
        }
    }

    buildTypes {
        debug {
            signingConfig = signingConfigs.getByName("homecam")
        }
        // 운영(OTA) 빌드(SECR-03). debuggable이 아니라 adb run-as로 토큰·녹화를 읽을 수 없다.
        // debug와 같은 키로 서명하므로 debug로 깔린 공기계에 그대로 업데이트되고 데이터도 유지된다.
        release {
            isMinifyEnabled = false
            isDebuggable = false
            signingConfig = signingConfigs.getByName("homecam")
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
        // 호흡 합성 영상 시험이 길어서 시험 묶음(class)을 4개 프로세스에 나눠 돌린다. 합성 무늬를 프로세스마다 들고 있어 힙을 늘린다
        unitTests.all { it.maxParallelForks = 4; it.maxHeapSize = "1g" }
    }
}

dependencies {
    // 앱 내장 WebRTC(VIEW-08). Google libwebrtc의 Maven 배포판.
    implementation("io.getstream:stream-webrtc-android:1.3.10")

    testImplementation("junit:junit:4.13.2")
    // 단위 시험은 JVM에서 돌므로 android.jar의 org.json 대신 실제 구현을 쓴다.
    testImplementation("org.json:json:20250517")
}

// 앱 업데이트 묶음(IFC-12): RPi에 올릴 APK와 버전 정보 JSON을 app/build/ota/에 만든다.
//   gradlew :app:otaPackage → homecam-<버전>.apk, homecam-<버전>.json (release 빌드, SECR-03)
tasks.register("otaPackage") {
    group = "homecam"
    description = "RPi에 올릴 업데이트 APK와 버전 정보(JSON)를 만든다"
    // 운영 배포는 release 빌드(SECR-03). 개발·시험은 지금처럼 assembleDebug·installDebug
    dependsOn("assembleRelease")
    val apkFile = layout.buildDirectory.file("outputs/apk/release/app-release.apk")
    val outDir = layout.buildDirectory.dir("ota")
    val ver = appVersion
    val code = appVersionCode
    val date = buildDate
    inputs.file(apkFile)
    inputs.property("version", ver)
    inputs.property("buildDate", date)
    outputs.dir(outDir)
    doLast {
        val dir = outDir.get().asFile.apply { mkdirs() }
        val apk = apkFile.get().asFile.copyTo(dir.resolve("homecam-$ver.apk"), overwrite = true)
        val md = MessageDigest.getInstance("SHA-256")
        apk.inputStream().use { input ->
            val buf = ByteArray(64 * 1024)
            while (true) {
                val n = input.read(buf)
                if (n < 0) break
                md.update(buf, 0, n)
            }
        }
        val sha = md.digest().joinToString("") { "%02x".format(it) }
        dir.resolve("homecam-$ver.json").writeText(
            """{"version":"$ver","version_code":$code,"build_date":"$date","size":${apk.length()},"sha256":"$sha"}""" + "\n",
        )
        println("OTA: ${apk.name} ${apk.length()} bytes sha256=$sha")
    }
}
