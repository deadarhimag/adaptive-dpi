package org.adaptivedpi.android.testing;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.InvalidPathException;
import java.nio.file.Path;
import java.time.Instant;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.junit.internal.AssumptionViolatedException;
import org.junit.rules.TestRule;
import org.junit.runner.Description;
import org.junit.runners.model.Statement;

import static java.nio.file.LinkOption.NOFOLLOW_LINKS;
import static java.nio.file.StandardOpenOption.APPEND;
import static java.nio.file.StandardOpenOption.CREATE_NEW;

/** Opt-in test evidence, separate from the JUnit result. */
public final class JvmMethodJournal implements TestRule {
    private static final Pattern EXPERIMENT = Pattern.compile("[0-9a-f]{32}");
    private static final Pattern METHOD = Pattern.compile("([A-Za-z0-9_.$#]+)(?:\\[([0-9]+)(?::.*)?\\])?");
    private static final Pattern OPERATION = Pattern.compile("[a-z][a-z0-9-]*");

    private final String module;
    private final String task;
    private final String experiment;
    private final Path root;
    private volatile Writer active;

    private JvmMethodJournal(String module, String task, String experiment, Path root) {
        this.module = module;
        this.task = task;
        this.experiment = experiment;
        this.root = root;
    }

    public static JvmMethodJournal forEngine() {
        return fromEnvironment("engine", ":engine:test");
    }

    public static JvmMethodJournal forApp() {
        return fromEnvironment("app", ":app:testDebugUnitTest");
    }

    public static JvmMethodJournal engineFixture(String experiment, Path root, String methodId) {
        var journal = new JvmMethodJournal("engine", ":engine:test", experiment, root);
        journal.active = journal.writer(methodId);
        return journal;
    }

    private static JvmMethodJournal fromEnvironment(String module, String task) {
        String directory = System.getenv("ADPI_JVM_METHOD_EVENTS_DIR");
        Path root = null;
        try {
            if (directory != null) root = Path.of(directory);
        } catch (InvalidPathException ignored) {
            // An unconfigured or invalid destination must not change the test outcome.
        }
        return new JvmMethodJournal(module, task, System.getenv("ADPI_JVM_EXPERIMENT_ID"), root);
    }

    private Writer writer(String identity) {
        if (root == null || !root.isAbsolute() || !Files.isDirectory(root, NOFOLLOW_LINKS)
                || experiment == null || !EXPERIMENT.matcher(experiment).matches()) return null;

        Matcher method = METHOD.matcher(identity);
        if (!method.matches()) return null;
        String normalized = method.group(1);
        if (method.group(2) != null) normalized += "[" + method.group(2) + "]";
        return new Writer(normalized);
    }

    @Override public Statement apply(Statement base, Description description) {
        return new Statement() {
            @Override public void evaluate() throws Throwable {
                String type = description.getClassName();
                String name = description.getMethodName();
                active = type == null || name == null ? null : writer(type + "#" + name);
                if (active == null) {
                    base.evaluate();
                    return;
                }
                Operation method = start("method", -1, false);
                try {
                    base.evaluate();
                } catch (AssumptionViolatedException skip) {
                    end(method, "skipped", ",\"skipReason\":\"junit-assumption\"");
                    throw skip;
                } catch (Throwable failure) {
                    String kind = failure instanceof AssertionError ? "assertion" : "other";
                    end(method, "failed", ",\"failureType\":\"" + kind + "\"");
                    throw failure;
                } finally {
                    active = null;
                }
                end(method, "passed", "");
            }
        };
    }

    public static final class Operation {
        private final Writer writer;
        private final int parentSequence;
        private final String name;
        private final long limitMs;
        private final boolean interruptExpected;
        private final long ticks = System.nanoTime();

        private Operation(Writer writer, int parentSequence, String name, long limitMs, boolean interruptExpected) {
            this.writer = writer;
            this.parentSequence = parentSequence;
            this.name = name;
            this.limitMs = limitMs;
            this.interruptExpected = interruptExpected;
        }
    }

    public Operation start(String operation, long limitMs, boolean interruptExpected) {
        String expected = limitMs < 0 ? "" : ",\"expected\":{\"" +
                (interruptExpected ? "interrupted" : "completed") + "\":true}";
        return begin(operation, limitMs, interruptExpected, expected);
    }

    private Operation begin(String operation, long limitMs, boolean interruptExpected, String expected) {
        Writer writer = active;
        int sequence = 0;
        if (writer != null && OPERATION.matcher(operation).matches()) {
            sequence = writer.write(operation, "start", 0, limitMs, expected);
        }
        return new Operation(writer, sequence, operation, limitMs, interruptExpected);
    }

    public void verify(String operation, Runnable assertion) {
        Operation check = begin(operation, -1, false, ",\"expected\":{\"matches\":true}");
        try {
            assertion.run();
        } catch (AssertionError failure) {
            end(check, "failed", ",\"assertion\":\"check-passed\",\"observed\":{\"matches\":false},\"failureType\":\"assertion\"");
            throw failure;
        } catch (RuntimeException failure) {
            end(check, "failed", ",\"failureType\":\"other\"");
            throw failure;
        }
        end(check, "passed", ",\"observed\":{\"matches\":true}");
    }

    public long finishWait(Operation operation, boolean conditionMet, String failureType) {
        String observed = operation.interruptExpected ? "interrupted" : "completed";
        String details = ",\"observed\":{\"" + observed + "\":" + conditionMet + "}";
        if (!conditionMet) {
            String assertion = operation.interruptExpected ? "interrupted-within-limit" : "completed-within-limit";
            String kind = switch (failureType) {
                case "timeout", "interrupted", "future-failed", "assertion" -> failureType;
                default -> "other";
            };
            details += ",\"assertion\":\"" + assertion + "\",\"failureType\":\"" + kind + "\"";
        }
        return end(operation, conditionMet ? "passed" : "failed", details);
    }

    private long end(Operation operation, String phase, String details) {
        long elapsed = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - operation.ticks);
        if (operation.parentSequence != 0) {
            operation.writer.write(operation.name, phase, operation.parentSequence, operation.limitMs,
                    ",\"elapsedMs\":" + elapsed + details);
        }
        return elapsed;
    }

    private final class Writer {
        private final String methodId;
        private final String instance = UUID.randomUUID().toString();
        private final Path file = root.resolve(module).resolve(instance + ".jsonl");
        private int sequence;
        private boolean available = true;

        private Writer(String methodId) {
            this.methodId = methodId;
        }

        private synchronized int write(String operation, String phase, int start, long limitMs, String details) {
            if (!available) return 0;
            int number = sequence + 1;
            String limit = limitMs < 0 ? "" : ",\"limitMs\":" + limitMs;
            String line = "{\"schemaVersion\":1,\"experimentId\":\"" + experiment +
                    "\",\"module\":\"" + module + "\",\"task\":\"" + task +
                    "\",\"methodId\":\"" + methodId + "\",\"instanceId\":\"" + instance +
                    "\",\"sequence\":" + number + ",\"operationSequence\":" + (start == 0 ? number : start) +
                    ",\"operation\":\"" + operation + "\",\"phase\":\"" + phase +
                    "\",\"at\":\"" + Instant.now() + "\"" + limit + details + "}\n";
            try {
                if (number == 1) Files.createDirectories(file.getParent());
                if (!Files.isDirectory(file.getParent(), NOFOLLOW_LINKS)) {
                    available = false;
                    return 0;
                }
                Files.write(file, line.getBytes(StandardCharsets.UTF_8), number == 1 ? CREATE_NEW : APPEND, NOFOLLOW_LINKS);
                sequence = number;
                return number;
            } catch (IOException ignored) {
                available = false;
                System.err.println("JVM_METHOD_EVIDENCE unavailable module=" + module);
                return 0;
            }
        }
    }
}
