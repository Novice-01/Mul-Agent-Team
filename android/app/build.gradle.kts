plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.agentroom.app"
    compileSdk = 33

    defaultConfig {
        applicationId = "com.agentroom.app"
        minSdk = 24
        targetSdk = 33
        versionCode = 12
        // 版本号只有一个来源：仓库根目录 VERSION
        versionName = file("../../VERSION").readText().trim()

        // tsnet 的 Go 运行时四个 ABI 全塞进去 APK 会到 169 MB。
        // 现在新手机基本都是 arm64（Moke 也只支持 arm64），只留一个。
        ndk { abiFilters += "arm64-v8a" }
    }

    packagingOptions {
        // 压缩 .so，进一步把体积压下来
        jniLibs { useLegacyPackaging = true }
    }

    buildTypes {
        release {
            // 自用工具，不混淆：出问题堆栈还能看
            isMinifyEnabled = false
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_11
        targetCompatibility = JavaVersion.VERSION_11
    }

    kotlinOptions {
        jvmTarget = "11"
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.9.0")
    implementation("androidx.appcompat:appcompat:1.6.1")
    implementation("com.google.android.material:material:1.9.0")
    implementation("androidx.recyclerview:recyclerview:1.3.1")
    implementation("com.squareup.okhttp3:okhttp:4.11.0")

    // 应用内 Tailscale 客户端（Go/gomobile 编出来的 AAR）
    implementation(files("libs/tsnetbridge.aar"))
}
