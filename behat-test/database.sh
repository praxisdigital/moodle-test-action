#!/usr/bin/env bash
# Only operates on the disposable database created by this invocation.
set -euo pipefail
root=${BEHAT_OBSERVATIONS:?}
cidfile="$root/db.cid"
seed=ci_behat_0000
snapshot="$root/behat-seed.sql"

if [[ $1 == create ]]; then
  # Only the socket crosses the container boundary. The data directory is
  # disposable, and tmpfs grows on demand (Docker's default limit: half RAM).
  mkdir "$root/socket"
  run=(docker run -d --pull=never --name "$2" --cidfile "$cidfile" --network none)
  if [[ $DBTYPE == mysqli ]]; then
    "${run[@]}" --tmpfs /var/lib/mysql -v "$root/socket:/var/run/mysqld" \
      -e MYSQL_ROOT_PASSWORD=test -e MYSQL_DATABASE=test -e MYSQL_USER=test -e MYSQL_PASSWORD=test \
      "$3" --socket=/var/run/mysqld/mysqld.sock --character-set-server=utf8mb4 \
      --collation-server=utf8mb4_unicode_ci --innodb-flush-log-at-trx-commit=2 --skip-log-bin
  else
    "${run[@]}" --tmpfs /behat-db -e PGDATA=/behat-db/data -v "$root/socket:/var/run/postgresql" \
      -e POSTGRES_DB=test -e POSTGRES_USER=test -e POSTGRES_PASSWORD=test "$3" -c synchronous_commit=off
  fi
  exit 0
fi
cid=$(cat "$cidfile")
if [[ $DBTYPE == mysqli ]]; then
  sql=(docker exec -i -e MYSQL_PWD=test "$cid" mysql --protocol=tcp -h127.0.0.1 -uroot)
else
  sql=(docker exec -i -e PGPASSWORD=test "$cid" psql -X -v ON_ERROR_STOP=1 -h127.0.0.1 -Utest -d)
fi

create_db() {
  local db=$1
  if [[ $DBTYPE == mysqli ]]; then
    "${sql[@]}" test -e "CREATE DATABASE $db; GRANT ALL ON $db.* TO 'test'@'%';"
  else
    "${sql[@]}" test -c "CREATE DATABASE $db;"
  fi
}

case "$1" in
  init)
    # Both images briefly start a socket-only server during installation.
    # Probe loopback inside the container to wait for the final server.
    for ((i=0; i<90; i++)); do
      if echo 'SELECT 1;' | "${sql[@]}" test >/dev/null 2>&1; then
        create_db "$seed"
        exit 0
      fi
      [[ $(docker inspect -f '{{.State.Running}}' "$cid") == true ]] || exit 1
      sleep 1
    done
    echo "Database did not become ready." >&2
    exit 1
    ;;
  check)
    # Use the same socket, credentials and PHP driver as Moodle.
    php <<'PHP'
<?php
$dir = getenv('BEHAT_OBSERVATIONS') . '/socket';
if (getenv('DBTYPE') === 'mysqli') {
    $db = new mysqli('localhost', 'test', 'test', 'ci_behat_0000', 0, "$dir/mysqld.sock");
    exit($db->connect_errno || !$db->query('SELECT 1') ? 1 : 0);
}
$db = pg_connect("host=$dir user=test password=test dbname=ci_behat_0000");
exit(!$db || !pg_query($db, 'SELECT 1') ? 1 : 0);
PHP
    ;;
  snapshot)
    if [[ $DBTYPE == mysqli ]]; then
      docker exec -e MYSQL_PWD=test "$cid" mysqldump -uroot --single-transaction --hex-blob --set-gtid-purged=OFF "$seed" > "$snapshot"
    else
      docker exec "$cid" pg_dump -Utest --no-owner --no-acl "$seed" > "$snapshot"
    fi
    ;;
  restore)
    [[ $2 =~ ^[1-9][0-9]{0,2}$ ]]
    printf -v db 'ci_behat_%04d' "$2"
    create_db "$db"
    # Both replacements preserve byte length, including PHP serialized strings.
    LC_ALL=C sed -e "s/$seed/$db/g" -e "s/127\\.0\\.0\\.1:8000/127.0.0.1:$((8000 + $2))/g" "$snapshot" |
      "${sql[@]}" "$db"
    ;;
  *) exit 2 ;;
esac
