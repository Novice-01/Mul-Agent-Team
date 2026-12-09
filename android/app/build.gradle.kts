import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// 固定签名：debug 和 release 都用同一把 key。
// 不这么做的话，CI 每次在临时 runner 上现生成 debug keystore，每个 Release 的签名
// 都不一样，装新版必然报「应用未安装，请先卸载已安装版本」。
// 密钥本身不进仓库：本地放 android/agentroom.jks，CI 从 Secrets 还原。
val keystorePropsFile = rootProject.file("keystore.properties")
val keystoreProps = Properties().apply {
    if (keystorePropsFile.exists()) keystorePropsFile.inputStream().use { load(it) }
}
val keystoreFile = keystoreProps.getProperty("storeFile")?.let { rootProject.file(it) }
val hasKeystore = keystoreFile != null && keystoreFile.exists()

android {
    namespace = "com.agentroom.app"
    compileSdk = 33

    defaultConfig {
        applicationId = "com.agentroom.app"
        minSdk = 24
        targetSdk = 33
        versionCode = 29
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

    signingConfigs {
        if (hasKeystore) {
            create("shared") {
                storeFile = keystoreFile
                storePassword = keystoreProps.getProperty("storePassword")
                keyAlias = keystoreProps.getProperty("keyAlias")
                keyPassword = keystoreProps.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        debug {
            // 本地调试包和 CI 出的包必须是同一把 key，否则互相盖不上
            if (hasKeystore) signingConfig = signingConfigs.getByName("shared")
        }
        release {
            // 自用工具，不混淆：出问题堆栈还能看
            isMinifyEnabled = false
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            if (hasKeystore) signingConfig = signingConfigs.getByName("shared")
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
