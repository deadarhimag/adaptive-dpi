import com.android.build.api.variant.ApplicationAndroidComponentsExtension
import com.android.build.api.variant.LibraryAndroidComponentsExtension
import javax.xml.parsers.DocumentBuilderFactory
import javax.xml.transform.TransformerFactory
import javax.xml.transform.dom.DOMSource
import javax.xml.transform.stream.StreamResult
import org.w3c.dom.Element

plugins {
    alias(libs.plugins.android.application) apply false
    alias(libs.plugins.android.library) apply false
    alias(libs.plugins.kotlin.android) apply false
    alias(libs.plugins.kotlin.compose) apply false
    alias(libs.plugins.kotlin.jvm) apply false
    alias(libs.plugins.kotlin.serialization) apply false
}

// Английский служит резервом в values. Явное values-en позволяет Android
// выбрать английский перед другим поддерживаемым языком в списке предпочтений.
abstract class GenerateEnglishResources : DefaultTask() {
    @get:InputFiles
    @get:PathSensitive(PathSensitivity.RELATIVE)
    abstract val sourceDirectories: ListProperty<Directory>

    @get:OutputDirectory
    abstract val destination: DirectoryProperty

    @TaskAction
    fun generate() {
        val builder = DocumentBuilderFactory.newInstance().apply {
            isNamespaceAware = true
            setFeature("http://apache.org/xml/features/disallow-doctype-decl", true)
        }.newDocumentBuilder()
        val document = builder.newDocument()
        val resources = document.createElement("resources").also(document::appendChild)
        val translated = linkedMapOf<Pair<String, String>, Element>()
        for (directory in sourceDirectories.get()) {
            val files = directory.asFile.listFiles { file -> file.isFile && file.extension == "xml" }.orEmpty()
            for (file in files.sortedBy { it.name }) {
                val nodes = builder.parse(file).documentElement.childNodes
                for (index in 0 until nodes.length) {
                    val entry = nodes.item(index) as? Element ?: continue
                    val type = entry.tagName
                    if (type !in listOf("string", "plurals", "string-array")) continue
                    val key = type to entry.getAttribute("name")
                    if (entry.getAttribute("translatable") == "false") translated.remove(key)
                    else translated[key] = entry
                }
            }
        }
        for (entry in translated.values) resources.appendChild(document.importNode(entry, true))
        val output = destination.file("values-en/generated_strings.xml").get().asFile
        output.parentFile.mkdirs()
        TransformerFactory.newInstance().newTransformer().transform(DOMSource(document), StreamResult(output))
    }
}

fun Project.englishResources(variantName: String, buildType: String?) =
    tasks.register<GenerateEnglishResources>("generate${variantName.replaceFirstChar { it.uppercaseChar() }}EnglishResources") {
        val lab = "lab".takeIf {
            project.path == ":app" && buildType == "debug" &&
                project.providers.gradleProperty("adaptiveDpiLab").orNull == "true"
        }
        sourceDirectories.set(
            listOfNotNull("main", buildType, lab).distinct().map { layout.projectDirectory.dir("src/$it/res/values") },
        )
        destination.set(layout.buildDirectory.dir("generated/englishResources/$variantName"))
    }

project(":app") {
    plugins.withId("com.android.application") {
        extensions.configure<ApplicationAndroidComponentsExtension> {
            onVariants { variant ->
                variant.sources.res?.addGeneratedSourceDirectory(
                    englishResources(variant.name, variant.buildType),
                    GenerateEnglishResources::destination,
                )
            }
        }
    }
}

project(":vpn") {
    plugins.withId("com.android.library") {
        extensions.configure<LibraryAndroidComponentsExtension> {
            onVariants { variant ->
                variant.sources.res?.addGeneratedSourceDirectory(
                    englishResources(variant.name, variant.buildType),
                    GenerateEnglishResources::destination,
                )
            }
        }
    }
}
