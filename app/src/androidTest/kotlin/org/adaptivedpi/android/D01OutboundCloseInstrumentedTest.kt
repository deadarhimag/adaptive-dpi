package org.adaptivedpi.android

import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Test

class D01OutboundCloseInstrumentedTest {
    @Test(timeout = 60_000)
    fun outboundRetryKeepsStartBlockedUntilSocketRelease() {
        org.junit.Assume.assumeTrue(InstrumentationRegistry.getArguments().getString("d01OwnedEcho") == "true")
        ExtendedTunTransportInstrumentedTest().verifyOutboundRetryBlocksStartUntilSocketRelease()
    }
}
