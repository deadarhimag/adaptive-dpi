import java.nio.charset.StandardCharsets
import java.nio.file.Files
import java.nio.file.LinkOption
import java.nio.file.Paths
import java.nio.file.StandardOpenOption

// Gradle13 runs with configuration caching disabled, like the Stage 1B observer.
def invocation = System.getenv('ADPI_GRADLE_CI_INVOCATION')
def receipt = System.getenv('ADPI_GRADLE_CI_RECEIPT')
if (gradle.parent != null || !receipt || !(invocation in ['unit-tests', 'lint-apk'])) return

def taskStages = [:]
if (invocation == 'unit-tests') {
    taskStages[':engine:test'] = 'test-engine'
    ['app', 'vpn', 'designsystem'].each { module ->
        taskStages[":${module}:testDebugUnitTest".toString()] = "test-${module}".toString()
    }
} else {
    ['Debug', 'Release'].each { variant ->
        def buildType = variant.toLowerCase(java.util.Locale.ROOT)
        ['arm64-v8a', 'x86_64'].each { abi ->
            ['configureNdkBuild', 'buildNdkBuild'].each { operation ->
                taskStages[":vpn:${operation}${variant}[${abi}]".toString()] = "native-${buildType}-${abi}".toString()
            }
        }
        ['app', 'vpn', 'designsystem'].each { module ->
            ['lintAnalyze', 'lintReport', 'lint'].each { operation ->
                taskStages[":${module}:${operation}${variant}".toString()] = "lint-${buildType}".toString()
            }
            taskStages[":${module}:lintAnalyze${variant}UnitTest".toString()] = "lint-${buildType}".toString()
            if (variant == 'Debug') {
                taskStages[":${module}:lintAnalyzeDebugAndroidTest".toString()] = 'lint-debug'
            } else {
                ['lintVitalAnalyzeRelease', 'lintVitalReportRelease', 'lintVitalRelease'].each { operation ->
                    taskStages[":${module}:${operation}".toString()] = 'lint-release'
                }
            }
        }
        taskStages[":app:package${variant}".toString()] = "apk-${buildType}".toString()
    }
    taskStages[':app:packageDebugAndroidTest'] = 'apk-android-test'
}

def lock = new Object()
Throwable taskFailure = null
String stage = 'unknown'
boolean ambiguous = false
gradle.taskGraph.afterTask { task, state ->
    if (state.failure == null) return
    synchronized (lock) {
        if (taskFailure != null) {
            ambiguous = true
        } else {
            taskFailure = state.failure
            stage = taskStages.get(task.path, 'unknown')
        }
    }
}

gradle.buildFinished { result ->
    if (result.failure == null) return
    // Associate the one task failure with the actual terminal build exception.
    String operation = 'unknown'
    synchronized (lock) {
        if (!ambiguous && taskFailure != null) {
            Throwable cause = result.failure
            for (int depth = 0; cause != null && depth < 32; depth++) {
                if (cause.is(taskFailure)) {
                    operation = stage
                    break
                }
                cause = cause.cause
            }
        }
    }
    if (operation != 'unknown') {
        try {
            Files.newOutputStream(Paths.get(receipt), StandardOpenOption.WRITE, StandardOpenOption.APPEND,
                LinkOption.NOFOLLOW_LINKS).withCloseable { output ->
                output.write("${invocation}:${operation}\n".getBytes(StandardCharsets.US_ASCII))
            }
        } catch (IOException ignored) {
            // Diagnostics must not change the result of the build.
        }
    }
}
