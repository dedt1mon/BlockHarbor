package org.slf4j;
/** Owned minimum logging signature fixture. It is not included in the shipped agent. */
public interface Logger {
    void info(String message, Object first, Object second);
    void error(String message, Throwable failure);
}
