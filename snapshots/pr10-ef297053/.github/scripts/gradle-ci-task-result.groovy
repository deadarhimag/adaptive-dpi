import java.nio.charset.StandardCharsets
import java.nio.file.Files
import java.nio.file.LinkOption
import java.nio.file.Paths
import java.nio.file.StandardOpenOption

// Gradle13 runs with configuration caching disabled, like the Stage 1B observer.
def invocation = System.getenv('ADPI_GRADLE_CI_INVOCATION')
def receipt = System.getenv('ADPI_GRADLE_CI_RECEIPT')
if (gradle.parent != null || !(invocation in ['unit-tests', 'lint-apk'])) return

if (invocation == 'unit-tests') {
    def methodEvents = System.getenv('ADPI_JVM_METHOD_EVENTS_DIR')
    def methodExperiment = System.getenv('ADPI_JVM_EXPERIMENT_ID')
    if (methodEvents != null && methodExperiment != null) {
        def methods = [':engine:test', ':app:testDebugUnitTest', ':vpn:testDebugUnitTest']
        gradle.projectsEvaluated {
            gradle.rootProject.allprojects { project ->
                project.tasks.withType(org.gradle.api.tasks.testing.Test).configureEach { task ->
                    if (task.path in methods) {
                        task.environment 'ADPI_JVM_METHOD_EVENTS_DIR', methodEvents
                        task.environment 'ADPI_JVM_EXPERIMENT_ID', methodExperiment
                    }
                }
            }
        }
    }
}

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

def clockStart = System.getenv('ADPI_CI_PROGRESS_STARTED')
long startedAt = clockStart != null && clockStart ==~ /[0-9]{1,10}/ ?
    clockStart.toLong() : System.currentTimeMillis().intdiv(1000)
def taskProgress = { event, code ->
    if (code == null) return
    long elapsed = Math.max(0L, System.currentTimeMillis().intdiv(1000) - startedAt)
    String line = "CI_PROGRESS area=gradle event=${event} stage=${code} elapsed_s=${elapsed}"
    try {
        println(line)
    } catch (RuntimeException ignored) {
        // Progress does not participate in task or build outcomes.
    }
}

def lock = new Object()
gradle.taskGraph.beforeTask { task ->
    synchronized (lock) {
        taskProgress('start', taskStages[task.path])
    }
}
Throwable taskFailure = null
String stage = 'unknown'
boolean ambiguous = false
gradle.taskGraph.afterTask { task, state ->
    synchronized (lock) {
        def code = taskStages[task.path]
        if (state.failure == null) {
            taskProgress(state.skipped || !state.didWork ? 'skip' : 'done', code)
            return
        }
        // Task failures can coexist. Only the terminal observer confirms a result.
        taskProgress('task-failed', code)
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
    if (receipt && operation != 'unknown') {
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
