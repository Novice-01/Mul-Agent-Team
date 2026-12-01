// AGP 7.4.2 / Gradle 7.6.4 / JDK 11。
// 这台机器只有 JDK 8 和 11，AGP 8.x 强制要求 JDK 17，所以停在 7.4.2；
// compileSdk 33 对自用工具足够。
plugins {
    id("com.android.application") version "7.4.2" apply false
    id("org.jetbrains.kotlin.android") version "1.8.22" apply false
}
