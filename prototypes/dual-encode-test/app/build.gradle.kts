plugins {
    id("com.android.application")
}

android {
    namespace = "com.homecam.dualtest"
    compileSdk = 37

    defaultConfig {
        applicationId = "com.homecam.dualtest"
        minSdk = 29
        // 공기계(Galaxy S20 Ultra)의 마지막 OS가 Android 13이므로 13 기준으로 맞춘다.
        targetSdk = 33
        versionCode = 1
        versionName = "0.1"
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
}
