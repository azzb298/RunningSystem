\getenv dev_password POSTGRES_DEV_PASSWORD
\getenv test_password POSTGRES_TEST_PASSWORD
CREATE ROLE running_dev LOGIN PASSWORD :'dev_password';
CREATE ROLE running_test LOGIN PASSWORD :'test_password';
CREATE DATABASE running_dev OWNER running_dev;
CREATE DATABASE running_test OWNER running_test;
REVOKE CONNECT ON DATABASE running_dev FROM PUBLIC;
REVOKE CONNECT ON DATABASE running_test FROM PUBLIC;
GRANT CONNECT ON DATABASE running_dev TO running_dev;
GRANT CONNECT ON DATABASE running_test TO running_test;
