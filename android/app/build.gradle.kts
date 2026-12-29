import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// The release key stays outside the repo: ~/.config/dispatch/android/keystore.properties names the keystore and its
// passwords (`make android` creates both the first time).
val signing = Properties().apply {
    val f = file("${System.getProperty("user.home")}/.config/dispatch/android/keystore.properties")
    if (f.isFile) f.inputStream().use { load(it) }
}

android {
    namespace = "local.dispatch.assistant"
    compileSdk = 35

    defaultConfig {
        applicationId = "local.dispatch.assistant"
        minSdk = 29 // startAssistantActivity
        targetSdk = 35
        versionCode = 5
        versionName = "1.4"
    }

    signingConfigs {
        create("release") {
            if (signing.isNotEmpty()) {
                storeFile = file(signing.getProperty("storeFile"))
                storePassword = signing.getProperty("storePassword")
                keyAlias = signing.getProperty("keyAlias")
                keyPassword = signing.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            if (signing.isNotEmpty()) signingConfig = signingConfigs.getByName("release")
        }
    }

    // The conversation screen renders replies with the companion site's own Markdown renderer and sanitizer (chat.html)
    sourceSets["main"].assets.srcDir(layout.buildDirectory.dir("generated/vendorAssets"))

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}

// marked and DOMPurify as the companion site has them (dispatch/notes_viewer/static/vendor), so a reply reads the same here
val vendorAssets = tasks.register<Copy>("vendorAssets") {
    from(rootProject.file("../dispatch/notes_viewer/static/vendor")) { include("marked.min.js", "purify.min.js") }
    into(layout.buildDirectory.dir("generated/vendorAssets/vendor"))
}
tasks.named("preBuild") { dependsOn(vendorAssets) }

dependencies {
    // Google's code scanner (Play services): the setup QR code, with no camera permission or camera code here
    implementation("com.google.android.gms:play-services-code-scanner:16.1.0")
    testImplementation("junit:junit:4.13.2")
}
