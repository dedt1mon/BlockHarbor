module blockharbor.fixture.boot {
    requires java.desktop;
    provides java.util.function.Consumer with blockharbor.fixture.runtime.RuntimeConsumer;
}
