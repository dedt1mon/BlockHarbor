package blockharbor.join.bridge;
public final class OwnedWorkerLogFixture {
    public org.slf4j.Logger logger;
    public Exception exception;
    public String first, second;
    public OwnedWorkerLogFixture() { }
    public void run() {
        logger.error("Couldn't connect to server", exception);
        first = exception.getMessage(); second = exception.getMessage();
    }
}
