package org.adaptivedpi.android

import org.junit.Test

class VpnCallbackHandlerInstrumentedTest {
    @Test
    fun partialRegistrationRemovesItsCallbackBeforeQueuedAppWorkRuns() {
        VpnCallbackHandlerScenario.run()
    }
}
