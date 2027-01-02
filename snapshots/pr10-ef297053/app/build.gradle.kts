plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.compose)
}

fun gitOutput(vararg arguments: String): String = runCatching {
    val result = providers.exec {
        workingDir(rootDir)
        commandLine("git", *arguments)
        isIgnoreExitValue = true
    }
    if (result.result.get().exitValue == 0) result.standardOutput.asText.get().trim() else ""
}.getOrDefault("")

val gitRevision = gitOutput("rev-parse", "HEAD").takeIf { it.matches(Regex("[0-9a-f]{40}")) }
val hasLocalChanges = gitRevision != null &&
    gitOutput("-c", "core.fileMode=false", "status", "--porcelain").isNotEmpty()
val githubActions = providers.environmentVariable("GITHUB_ACTIONS").orNull == "true"
val minimumVersionCode = 25

fun requiredCiVariable(name: String): String =
    providers.environmentVariable(name).orNull?.takeIf { it.isNotEmpty() }
        ?: throw GradleException("Для подписи debug APK в GitHub Actions требуется $name.")

fun ciDebugVersionCode(runNumber: String?, workflowRef: String?): Int {
    val workflowPrefix = "deadarhimag/adaptive-dpi/.github/workflows/android-build.yml@refs/"
    if (workflowRef?.startsWith(workflowPrefix) != true || workflowRef.length == workflowPrefix.length) {
        throw GradleException("Счётчик versionCode закреплён за android-build.yml в adaptive-dpi.")
    }

    // В прежнем CI сборка 110.1 (run 48068550909) выпустила подписанный Debug APK с кодом 111.
    val previousDebugVersionCode = 111
    val maxVersionCode = 2_100_000_000
    val run = runNumber?.takeIf { it.matches(Regex("[1-9][0-9]*")) }?.toIntOrNull()
        ?.takeIf { it in 1..(maxVersionCode - previousDebugVersionCode) }
        ?: throw GradleException("Некорректный GITHUB_RUN_NUMBER для versionCode.")
    return previousDebugVersionCode + run
}

val ciRun = if (githubActions) requiredCiVariable("GITHUB_RUN_NUMBER") else null
val ciDebugCode = ciRun?.let {
    ciDebugVersionCode(it, providers.environmentVariable("GITHUB_WORKFLOW_REF").orNull)
}
val buildNumber = if (ciRun != null) {
    val attempt = requiredCiVariable("GITHUB_RUN_ATTEMPT")
    if (!attempt.matches(Regex("[1-9][0-9]*"))) {
        throw GradleException("Некорректный GITHUB_RUN_ATTEMPT.")
    }
    "$ciRun.$attempt"
} else "local"

android {
    namespace = "org.adaptivedpi.android"
    compileSdk = libs.versions.android.compile.get().toInt()

    defaultConfig {
        applicationId = "org.adaptivedpi.android"
        minSdk = libs.versions.android.min.get().toInt()
        targetSdk = libs.versions.android.compile.get().toInt()
        versionCode = minimumVersionCode
        versionName = "0.1.1"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
        resValue("string", "build_git_revision", gitRevision ?: "unknown")
        resValue("string", "build_git_modified", hasLocalChanges.toString())
        resValue("string", "build_number", buildNumber)
    }

    buildFeatures {
        compose = true
    }

    // Локальный подготовщик создаёт профиль только для AndroidTest.
    sourceSets.getByName("test").java.srcDir(rootProject.file("test-support/jvm/src/main/java"))

    sourceSets.getByName("androidTest").assets.srcDir(
        layout.buildDirectory.dir("generated/capacity-test-profile/assets")
    )

    if (githubActions) {
        val ciDebug = signingConfigs.create("ciDebug") {
            storeFile = file(requiredCiVariable("ANDROID_CI_DEBUG_KEYSTORE_PATH")).also {
                if (!it.isFile) throw GradleException("Файл CI debug keystore недоступен.")
            }
            storeType = "JKS"
            storePassword = requiredCiVariable("ANDROID_CI_DEBUG_STORE_PASSWORD")
            keyAlias = "adaptive-dpi-ci-debug"
            keyPassword = requiredCiVariable("ANDROID_CI_DEBUG_KEY_PASSWORD")
        }
        buildTypes.getByName("debug").signingConfig = ciDebug
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

if (ciDebugCode != null) {
    androidComponents.onVariants(androidComponents.selector().withBuildType("debug")) { variant ->
        variant.outputs.forEach { it.versionCode.set(ciDebugCode) }
    }
}

kotlin {
    jvmToolchain(17)
}

// Self-target AndroidTest runs without the tested app's Kotlin classes. Pass the
// resolved JAR as a test-only file so AGP does not subtract the app's stdlib module.
val safObserverKotlinRuntime = configurations.detachedConfiguration(
    dependencies.create(libs.kotlin.stdlib.get()),
).apply {
    isTransitive = false
    attributes.attribute(Usage.USAGE_ATTRIBUTE, objects.named(Usage.JAVA_RUNTIME))
}

// The same runtime AndroidX uses in the app must also be loadable in the
// self-target process. Extract only its bytecode, without the AAR manifest.
val safObserverTracingRuntime = configurations.detachedConfiguration(
    dependencies.create(libs.androidx.tracing.get()),
).apply {
    isTransitive = false
    attributes.attribute(Usage.USAGE_ATTRIBUTE, objects.named(Usage.JAVA_RUNTIME))
    attributes.attribute(LibraryElements.LIBRARY_ELEMENTS_ATTRIBUTE, objects.named("aar"))
}

val safObserverTracingDirectory = layout.buildDirectory.dir("intermediates/saf-observer-tracing")
val extractSafObserverTracing = tasks.register<Sync>("extractSafObserverTracing") {
    from({ zipTree(safObserverTracingRuntime.singleFile) }) {
        include("classes.jar")
        rename("classes.jar", "tracing.jar")
    }
    into(safObserverTracingDirectory)
}

dependencies {
    implementation(project(":designsystem"))
    implementation(project(":vpn"))
    implementation(platform(libs.compose.bom))
    implementation(libs.activity.compose)
    implementation(libs.androidx.core)
    implementation(libs.androidx.appcompat)
    implementation(libs.compose.foundation)
    implementation(libs.compose.material3)
    implementation(libs.compose.ui)
    implementation(libs.lifecycle.runtime.compose)
    testImplementation(libs.junit)
    androidTestImplementation(project(":engine"))
    androidTestImplementation(libs.androidx.test.core)
    androidTestImplementation(libs.androidx.test.runner)
    androidTestRuntimeOnly(files(safObserverKotlinRuntime))
    androidTestRuntimeOnly(files(safObserverTracingDirectory.map { it.file("tracing.jar") }).builtBy(extractSafObserverTracing))
    androidTestImplementation(platform(libs.compose.bom))
    androidTestImplementation(libs.compose.ui.test.junit4)
    androidTestImplementation(libs.junit)
}
