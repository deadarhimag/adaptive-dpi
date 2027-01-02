plugins {
    alias(libs.plugins.kotlin.jvm)
}

kotlin {
    jvmToolchain(17)
}

sourceSets.named("test") {
    java.srcDir(rootProject.file("test-support/jvm/src/main/java"))
}

dependencies {
    testImplementation(libs.junit)
}
