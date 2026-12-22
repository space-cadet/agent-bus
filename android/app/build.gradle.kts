plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "dev.agentbus.hub"
    compileSdk = 35

    defaultConfig {
        applicationId = "dev.agentbus.hub"
        minSdk = 26
        targetSdk = 35
        versionCode = 5
        versionName = "2.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            // Debug-signed for direct sideloading (same convention as process-monitor/android).
            signingConfig = signingConfigs.getByName("debug")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    lint {
        abortOnError = false
    }
}

// Zero runtime dependencies: pure Android framework.
dependencies {
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
}
