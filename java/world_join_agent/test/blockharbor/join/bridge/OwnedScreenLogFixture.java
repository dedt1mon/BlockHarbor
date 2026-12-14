package blockharbor.join.bridge;
public final class OwnedScreenLogFixture {
    public OwnedScreenLogFixture() { }
    public void connect(org.slf4j.Logger logger, String host) { logger.info("Connecting to {}, {}", host, 25565); }
    public void ordinary(org.slf4j.Logger logger, String host) { logger.info("Ordinary {} {}", host, 25565); }
}
