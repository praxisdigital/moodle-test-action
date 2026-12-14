#!/usr/bin/env bash
# Only operates on the disposable database created by this invocation.
set -euo pipefail
cidfile="$RUNNER_TEMP/behat-db.cid"
seed=ci_behat_0000
snapshot="$RUNNER_TEMP/behat-seed.sql"

if [[ $1 == start ]]; then
  if [[ $DBTYPE == mysqli ]]; then
    docker run -d --cidfile "$cidfile" -p 127.0.0.1:3306:3306 \
      -e MYSQL_ROOT_PASSWORD=test -e MYSQL_DATABASE=test -e MYSQL_USER=test -e MYSQL_PASSWORD=test \
      "mysql:$DB_IMAGE_VERSION" --character-set-server=utf8mb4 --collation-server=utf8mb4_unicode_ci \
      --innodb-flush-log-at-trx-commit=2 --sync-binlog=0
  else
    docker run -d --cidfile "$cidfile" -p 127.0.0.1:5432:5432 \
      -e POSTGRES_DB=test -e POSTGRES_USER=test -e POSTGRES_PASSWORD=test "postgres:$DB_IMAGE_VERSION"
  fi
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
  start)
    for ((i=0; i<90; i++)); do
      if echo 'SELECT 1;' | "${sql[@]}" test >/dev/null 2>&1; then break; fi
      sleep 1
    done
    create_db "$seed"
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
