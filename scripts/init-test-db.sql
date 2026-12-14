CREATE DATABASE IF NOT EXISTS prismeval_test
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_0900_as_cs;
GRANT ALL PRIVILEGES ON prismeval_test.* TO 'prismeval'@'%';
-- Observe the blocking connection in the heartbeat fencing integration test.
GRANT SELECT (BLOCKING_THREAD_ID, REQUESTING_THREAD_ID) ON performance_schema.data_lock_waits TO 'prismeval'@'%';
GRANT SELECT (THREAD_ID, PROCESSLIST_ID) ON performance_schema.threads TO 'prismeval'@'%';
FLUSH PRIVILEGES;
