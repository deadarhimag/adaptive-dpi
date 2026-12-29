import java.io.StringReader
import javax.xml.parsers.DocumentBuilderFactory
import org.w3c.dom.Element
import org.xml.sax.InputSource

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

val packagedLocales = providers.fileContents(layout.projectDirectory.file("src/main/res/xml/app_locales.xml")).asText.map { xml ->
    val builder = DocumentBuilderFactory.newInstance().apply {
        isNamespaceAware = true
        setFeature("http://apache.org/xml/features/disallow-doctype-decl", true)
    }.newDocumentBuilder()
    val locales = builder.parse(InputSource(StringReader(xml))).getElementsByTagName("locale")
    (0 until locales.length).map { index ->
        val tag = (locales.item(index) as Element).getAttributeNS("http://schemas.android.com/apk/res/android", "name")
        require(tag.isNotEmpty()) { "В app_locales.xml указан пустой языковой тег" }
        if ('-' in tag) "b+${tag.replace('-', '+')}" else tag
    }.also { require(it.isNotEmpty()) { "Список языков приложения пуст" } }
}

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

    val labDebug = providers.gradleProperty("adaptiveDpiLab").orNull == "true"
    val baseId = requireNotNull(defaultConfig.applicationId)
    buildTypes.getByName("debug") {
        if (labDebug) applicationIdSuffix = ".lab"
        val targetId = baseId + applicationIdSuffix.orEmpty()
        manifestPlaceholders["probeTestPackage"] = "$targetId.test"
        manifestPlaceholders["probePermission"] = "$targetId.permission.TRANSPORT_PROBE"
    }
    if (labDebug) sourceSets.getByName("debug").res.srcDir("src/lab/res")

    buildFeatures {
        compose = true
    }

    androidResources.localeFilters.addAll(packagedLocales.get())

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
    androidTestImplementation(libs.androidx.test.core)
    androidTestImplementation(libs.androidx.test.runner)
    androidTestImplementation(platform(libs.compose.bom))
    androidTestImplementation(libs.compose.ui.test.junit4)
    // Compose UI Test транзитивно запрашивает Espresso с недоступным на API 37 InputManager.getInstance().
    androidTestImplementation(libs.androidx.test.espresso.core)
    androidTestImplementation(libs.junit)
    testImplementation(libs.junit)
}
