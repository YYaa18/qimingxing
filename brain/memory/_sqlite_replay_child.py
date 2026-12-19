"""Standard-library-only child. Input is data, never Python source."""
import json
import resource
import sys
import time


class Rejected(Exception):
    pass


def main(sql):
    resource.setrlimit(resource.RLIMIT_CPU, (2, 2))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    fixture, (apply, undo) = json.load(sys.stdin)
    table = '"' + fixture["table"] + '"'
    columns = ['"' + c + '"' for c in fixture["columns"]]
    before, after = fixture["before"], fixture["after"]
    deadline = time.monotonic() + 2.5
    checks = []
    operations = {
        sql.SQLITE_SELECT, sql.SQLITE_READ, sql.SQLITE_INSERT, sql.SQLITE_UPDATE,
        sql.SQLITE_DELETE, sql.SQLITE_TRANSACTION, sql.SQLITE_CREATE_TABLE,
        sql.SQLITE_CREATE_TEMP_TABLE, sql.SQLITE_CREATE_INDEX, sql.SQLITE_CREATE_TEMP_INDEX,
        sql.SQLITE_DROP_TEMP_TABLE, sql.SQLITE_DROP_TEMP_INDEX, sql.SQLITE_SAVEPOINT,
    }
    functions = {
        "abs", "changes", "coalesce", "count", "date", "datetime", "ifnull", "length",
        "lower", "max", "min", "nullif", "round", "strftime", "substr", "sum", "upper",
        "typeof", "total", "trim", "last_insert_rowid",
    }

    def authorize(action, first, second, schema, source):
        if action == sql.SQLITE_FUNCTION:
            return sql.SQLITE_OK if second in functions else sql.SQLITE_DENY
        if action not in operations or schema not in (None, "main", "temp"):
            return sql.SQLITE_DENY
        if (action in (sql.SQLITE_INSERT, sql.SQLITE_UPDATE, sql.SQLITE_DELETE)
                and first.lower() == fixture["table"].lower() and not db.in_transaction):
            return sql.SQLITE_DENY
        if action == sql.SQLITE_CREATE_TEMP_TABLE and first.lower() == fixture["table"].lower():
            return sql.SQLITE_DENY
        return sql.SQLITE_OK

    def connect():
        db = sql.connect(":memory:", isolation_level=None, cached_statements=0)
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA hard_heap_limit=33554432")
        db.execute("PRAGMA max_page_count=512")
        db.setlimit(sql.SQLITE_LIMIT_ATTACHED, 0)
        db.setlimit(sql.SQLITE_LIMIT_LENGTH, 256 * 1024)
        db.setlimit(sql.SQLITE_LIMIT_VDBE_OP, 20000)
        db.setlimit(sql.SQLITE_LIMIT_EXPR_DEPTH, 64)
        db.set_progress_handler(lambda: time.monotonic() > deadline, 1000)
        return db

    def reopen(previous):
        snapshot = previous.serialize()
        previous.close()
        fresh = connect()
        fresh.deserialize(snapshot)
        return fresh

    def insert(row):
        db.execute(f"INSERT INTO main.{table} VALUES ({','.join('?' for _ in row)})", row)

    def assert_rows(expected):
        rows = db.execute(f"SELECT * FROM main.{table}").fetchmany(len(before) + 1)
        if len(rows) != len(expected):
            raise Rejected("行数发生意外变化")
        actual = {r[0]: r for r in rows}
        for n, row in enumerate(expected, 1):
            if row[0] not in actual:
                raise Rejected(f"第{n}行主键缺失")
            for col, value, observed in zip(columns, row, actual[row[0]]):
                if type(value) is not type(observed) or value != observed:
                    raise Rejected(f"第{n}行 {col} 的值或类型不符，请检查方向、重复调整和空值恢复")

    def run(script, expected, *, repeat=False, missing=False, drift=False):
        conflict = False
        db.set_authorizer(authorize)
        try:
            db.executescript(script)
        except sql.IntegrityError:
            conflict = True
            if not (repeat or missing or drift):
                raise Rejected("约束冲突，请核对数据和约束条件")
        except sql.Error as exc:
            raise Rejected("SQL 执行失败或操作不允许：" + getattr(exc, "sqlite_errorname", "SQLITE_ERROR"))
        finally:
            db.set_authorizer(None)
        if db.in_transaction:
            raise Rejected("事务未关闭，请确保成功提交、失败完整回滚")
        if drift and conflict:
            assert_rows(expected)
            return "约束拦截且已关闭事务，原值保持"
        if drift:
            # A changed starting point may be refused or supported. In the
            # latter case undo must recover the actual values, not constants.
            try:
                assert_rows(expected)
            except Rejected:
                return "changed"
            return "未修改"
        assert_rows(expected)

    stage = "正向"
    try:
        db = connect()
        db.execute(f"CREATE TABLE {table} ({columns[0]} PRIMARY KEY NOT NULL, {','.join(columns[1:])})")
        for row in before:
            insert(row)
        seed = db.serialize()
        run(apply, after)
        checks.append(stage)
        applied = db.serialize()
        stage = "正向重放"
        db = reopen(db)
        run(apply, after, repeat=True)
        checks.append(stage)
        stage = "换连接撤销"
        db = reopen(db)
        run(undo, before)
        checks.append(stage)
        stage = "撤销重放"
        db = reopen(db)
        run(undo, before, repeat=True)
        checks.append(stage)
        db.close()
        for label, baseline, initial, expected, script in (
            ("正向", seed, before, after, apply),
            ("撤销", applied, after, before, undo),
        ):
            for i, row in enumerate(initial):
                if row == expected[i]:
                    continue
                stage = f"{label}缺第{i+1}行回滚"
                db = connect()
                db.deserialize(baseline)
                db.execute(f"DELETE FROM main.{table} WHERE {columns[0]}=?", (row[0],))
                run(script, initial[:i] + initial[i+1:], missing=True)
                checks.append(stage)
                stage = f"{label}补第{i+1}行后重试"
                insert(row)
                run(script, expected)
                checks.append(stage)
                db.close()
        for i, (old, new) in enumerate(zip(before, after)):
            for j, (value, target) in enumerate(zip(old, new)):
                if value == target or type(value) is not int or abs(value) >= 2**62:
                    continue
                stage = f"第{i+1}行{columns[j]}原值偏移"
                changed = [r.copy() for r in before]
                changed[i][j] += 1 if not isinstance(target, int) or value >= target else -1
                db = connect()
                db.deserialize(seed)
                db.execute(f"UPDATE main.{table} SET {columns[j]}=? WHERE {columns[0]}=?",
                           (changed[i][j], old[0]))
                drift_status = run(apply, changed, drift=True)
                if drift_status == "changed":
                    db = reopen(db)
                    run(undo, changed)
                    checks.append(stage + "后撤销恢复")
                else:
                    checks.append(stage + "时" + drift_status)
                db.close()
    except Rejected as e:
        result = {"status": "rejected", "checks": checks, "issue": f"{stage}：{e}"}
    else:
        result = {"status": "passed", "checks": checks}
    print(json.dumps(result))
