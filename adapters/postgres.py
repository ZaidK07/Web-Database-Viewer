import os
import re
import subprocess
from .pool import global_pool

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None
    dict_row = None


class PostgreSQLAdapter:
    engine = 'postgresql'

    def __init__(self, profile):
        if psycopg is None:
            raise RuntimeError('PostgreSQL support is not installed. Run: pip install psycopg[binary]')
        self.profile = profile
        self.schema = profile.get('schema') or 'public'

    @staticmethod
    def _is_missing_database_error(error):
        if getattr(error, 'sqlstate', None) == '3D000':
            return True
        if psycopg is not None and isinstance(error, psycopg.errors.InvalidCatalogName):
            return True
        return bool(re.search(r'database\s+"[^"]+"\s+does not exist', str(error), re.IGNORECASE))

    def _maintenance_candidates(self, exclude=None):
        candidates = []
        seen = set()
        for name in (
            self.profile.get('maintenance_database'),
            'postgres',
            self.profile.get('user'),
            *(self.profile.get('databases') or []),
            'template1',
        ):
            if name and name != exclude and name not in seen:
                seen.add(name)
                candidates.append(name)
        return candidates

    def _connect_db(self, dbname, dict_rows=True, timeout=5, pooled=True, autocommit=False):
        kwargs = {
            'host': self.profile['host'], 'port': self.profile['port'],
            'user': self.profile['user'], 'password': self.profile['password'],
            'dbname': dbname,
        }
        if timeout:
            kwargs['connect_timeout'] = timeout
        if dict_rows:
            kwargs['row_factory'] = dict_row
        if self.profile.get('sslmode'):
            kwargs['sslmode'] = self.profile['sslmode']
        if autocommit:
            kwargs['autocommit'] = True

        if not pooled or autocommit:
            return psycopg.connect(**kwargs)

        pool_key = ('postgres', self.profile.get('name'), self.profile['host'], self.profile['port'],
                    self.profile['user'], dbname, self.profile.get('sslmode', ''), dict_rows)

        def creator():
            return psycopg.connect(**kwargs)

        def validator(conn):
            return not getattr(conn, 'closed', False) and not getattr(conn, 'broken', False)

        return global_pool.get_connection(pool_key, creator, validator)

    def _connect_maintenance(self, dict_rows=True, timeout=5, pooled=True, autocommit=False, exclude=None):
        last_error = None
        for dbname in self._maintenance_candidates(exclude=exclude):
            try:
                return self._connect_db(dbname, dict_rows=dict_rows, timeout=timeout,
                                        pooled=pooled, autocommit=autocommit)
            except Exception as error:
                if not self._is_missing_database_error(error):
                    raise
                last_error = error
        if last_error is not None:
            raise last_error
        raise RuntimeError('No PostgreSQL maintenance database available')

    def connect(self, database=None, admin=False, dict_rows=True, timeout=5, pooled=True, autocommit=False):
        if database:
            return self._connect_db(database, dict_rows=dict_rows, timeout=timeout,
                                    pooled=pooled, autocommit=autocommit)
        return self._connect_maintenance(dict_rows=dict_rows, timeout=timeout,
                                         pooled=pooled, autocommit=autocommit)

    @staticmethod
    def quote(name):
        return '"' + str(name).replace('"', '""') + '"'

    def table_ref(self, table):
        return f'{self.quote(self.schema)}.{self.quote(table)}'

    def insert_suffix(self, primary_keys):
        return f' RETURNING {self.quote(primary_keys[0])}' if primary_keys else ''

    def list_databases(self):
        with self.connect() as conn, conn.cursor() as cursor:
            cursor.execute('SELECT datname FROM pg_database WHERE datallowconn ORDER BY datname')
            return [row['datname'] for row in cursor.fetchall()]

    def create_database(self, name):
        alt_db = None
        with self._connect_maintenance(dict_rows=False, pooled=False, autocommit=True) as conn:
            current_db = getattr(getattr(conn, 'info', None), 'dbname', None)
            if current_db != 'template1':
                with conn.cursor() as cursor:
                    cursor.execute(f'CREATE DATABASE {self.quote(name)}')
                return
            with conn.cursor() as cursor:
                cursor.execute('''
                    SELECT datname FROM pg_database
                    WHERE datallowconn AND NOT datistemplate
                      AND has_database_privilege(datname, 'CONNECT')
                    ORDER BY datname LIMIT 1
                ''')
                row = cursor.fetchone()
                alt_db = row[0] if row else None
            if not alt_db:
                with conn.cursor() as cursor:
                    cursor.execute(f'CREATE DATABASE {self.quote(name)} TEMPLATE template0')
                return
        with self._connect_db(alt_db, dict_rows=False, pooled=False, autocommit=True) as conn:
            with conn.cursor() as cursor:
                cursor.execute(f'CREATE DATABASE {self.quote(name)}')

    def drop_database(self, name):
        host, port = self.profile['host'], self.profile['port']
        global_pool.clear_where(
            lambda k: isinstance(k, tuple) and len(k) > 5 and k[0] == 'postgres'
            and k[2] == host and k[3] == port and k[5] == name
        )
        with self._connect_maintenance(dict_rows=False, pooled=False, autocommit=True, exclude=name) as conn:
            with conn.cursor() as cursor:
                cursor.execute(f'DROP DATABASE {self.quote(name)}')

    def list_tables(self, conn):
        with conn.cursor() as cursor:
            cursor.execute('''SELECT table_name FROM information_schema.tables
                              WHERE table_schema = %s AND table_type = 'BASE TABLE'
                              ORDER BY table_name''', (self.schema,))
            return [row['table_name'] for row in cursor.fetchall()]

    def list_views(self, conn):
        with conn.cursor() as cursor:
            cursor.execute('''SELECT table_name FROM information_schema.tables
                              WHERE table_schema = %s AND table_type = 'VIEW'
                              ORDER BY table_name''', (self.schema,))
            return [row['table_name'] for row in cursor.fetchall()]

    def columns(self, conn, table):
        with conn.cursor() as cursor:
            cursor.execute('''
                SELECT c.column_name AS "Field",
                       pg_catalog.format_type(a.atttypid, a.atttypmod) AS "Type",
                       CASE WHEN c.is_nullable = 'YES' THEN 'YES' ELSE 'NO' END AS "Null",
                       CASE WHEN EXISTS (
                           SELECT 1
                           FROM information_schema.table_constraints ptc
                           JOIN information_schema.key_column_usage pkcu
                             ON ptc.constraint_name = pkcu.constraint_name
                            AND ptc.constraint_schema = pkcu.constraint_schema
                           WHERE ptc.constraint_type = 'PRIMARY KEY'
                             AND ptc.table_schema = c.table_schema
                             AND ptc.table_name = c.table_name
                             AND pkcu.column_name = c.column_name
                       ) THEN 'PRI' ELSE '' END AS "Key",
                       c.column_default AS "Default",
                       CASE WHEN c.is_identity = 'YES' OR c.column_default LIKE 'nextval(%%' THEN 'auto_increment' ELSE '' END AS "Extra"
                FROM information_schema.columns c
                JOIN pg_catalog.pg_namespace n ON n.nspname = c.table_schema
                JOIN pg_catalog.pg_class cl ON cl.relnamespace = n.oid AND cl.relname = c.table_name
                JOIN pg_catalog.pg_attribute a ON a.attrelid = cl.oid AND a.attname = c.column_name
                WHERE c.table_schema = %s AND c.table_name = %s
                ORDER BY c.ordinal_position
            ''', (self.schema, table))
            return list(cursor.fetchall())

    def primary_keys(self, conn, table):
        with conn.cursor() as cursor:
            cursor.execute('''
                SELECT kcu.column_name
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name AND tc.constraint_schema = kcu.constraint_schema
                WHERE tc.constraint_type = 'PRIMARY KEY' AND tc.table_schema = %s AND tc.table_name = %s
                ORDER BY kcu.ordinal_position
            ''', (self.schema, table))
            return [row['column_name'] for row in cursor.fetchall()]

    def foreign_keys(self, conn, database, table):
        with conn.cursor() as cursor:
            cursor.execute('''
                SELECT kcu.column_name, ccu.table_name AS foreign_table_name,
                       ccu.column_name AS foreign_column_name
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name AND tc.constraint_schema = kcu.constraint_schema
                JOIN information_schema.constraint_column_usage ccu
                  ON ccu.constraint_name = tc.constraint_name AND ccu.constraint_schema = tc.constraint_schema
                WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = %s AND tc.table_name = %s
            ''', (self.schema, table))
            return {row['column_name']: {'table': row['foreign_table_name'],
                    'column': row['foreign_column_name']} for row in cursor.fetchall()}

    def get_schema(self, conn, database, tables, views):
        objects = set(tables) | set(views)
        schema = {obj: {'columns': [], 'primary_keys': [], 'foreign_keys': {}} for obj in objects}
        if not objects:
            return schema

        with conn.cursor() as cursor:
            # 1. Bulk columns query
            cursor.execute('''
                SELECT c.table_name,
                       c.column_name AS "Field",
                       pg_catalog.format_type(a.atttypid, a.atttypmod) AS "Type",
                       CASE WHEN c.is_nullable = 'YES' THEN 'YES' ELSE 'NO' END AS "Null",
                       CASE WHEN EXISTS (
                           SELECT 1
                           FROM information_schema.table_constraints ptc
                           JOIN information_schema.key_column_usage pkcu
                             ON ptc.constraint_name = pkcu.constraint_name
                            AND ptc.constraint_schema = pkcu.constraint_schema
                           WHERE ptc.constraint_type = 'PRIMARY KEY'
                             AND ptc.table_schema = c.table_schema
                             AND ptc.table_name = c.table_name
                             AND pkcu.column_name = c.column_name
                       ) THEN 'PRI' ELSE '' END AS "Key",
                       c.column_default AS "Default",
                       CASE WHEN c.is_identity = 'YES' OR c.column_default LIKE 'nextval(%%' THEN 'auto_increment' ELSE '' END AS "Extra"
                FROM information_schema.columns c
                JOIN pg_catalog.pg_namespace n ON n.nspname = c.table_schema
                JOIN pg_catalog.pg_class cl ON cl.relnamespace = n.oid AND cl.relname = c.table_name
                JOIN pg_catalog.pg_attribute a ON a.attrelid = cl.oid AND a.attname = c.column_name
                WHERE c.table_schema = %s
                ORDER BY c.table_name, c.ordinal_position
            ''', (self.schema,))
            for row in cursor.fetchall():
                tbl = row['table_name']
                if tbl in schema:
                    schema[tbl]['columns'].append({
                        'Field': row['Field'],
                        'Type': row['Type'],
                        'Null': row['Null'],
                        'Key': row['Key'],
                        'Default': row['Default'],
                        'Extra': row['Extra'],
                    })

            # 2. Bulk primary keys query
            cursor.execute('''
                SELECT tc.table_name, kcu.column_name
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name AND tc.constraint_schema = kcu.constraint_schema
                WHERE tc.constraint_type = 'PRIMARY KEY' AND tc.table_schema = %s
                ORDER BY tc.table_name, kcu.ordinal_position
            ''', (self.schema,))
            for row in cursor.fetchall():
                tbl = row['table_name']
                if tbl in schema:
                    schema[tbl]['primary_keys'].append(row['column_name'])

            # 3. Bulk foreign keys query
            cursor.execute('''
                SELECT tc.table_name, kcu.column_name, ccu.table_name AS foreign_table_name,
                       ccu.column_name AS foreign_column_name
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name AND tc.constraint_schema = kcu.constraint_schema
                JOIN information_schema.constraint_column_usage ccu
                  ON ccu.constraint_name = tc.constraint_name AND ccu.constraint_schema = tc.constraint_schema
                WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = %s
            ''', (self.schema,))
            for row in cursor.fetchall():
                tbl = row['table_name']
                if tbl in schema:
                    schema[tbl]['foreign_keys'][row['column_name']] = {
                        'table': row['foreign_table_name'],
                        'column': row['foreign_column_name']
                    }

        return schema

    def search_expression(self, column):
        return f'CAST({self.quote(column)} AS TEXT) ILIKE %s'

    def approximate_row_count(self, conn, database, table):
        try:
            with conn.cursor() as cursor:
                cursor.execute('''
                    SELECT c.reltuples::bigint AS est_count
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = %s AND c.relname = %s
                ''', (self.schema, table))
                row = cursor.fetchone()
                if row and row.get('est_count') is not None and row['est_count'] >= 0:
                    return int(row['est_count'])
        except Exception:
            pass
        return None

    @staticmethod
    def inserted_id(cursor, primary_keys):
        if not primary_keys or not cursor.description:
            return None
        row = cursor.fetchone()
        return row[primary_keys[0]] if row else None

    def _cli_env(self):
        env = os.environ.copy()
        if self.profile.get('password'):
            env['PGPASSWORD'] = self.profile['password']
        if self.profile.get('sslmode'):
            env['PGSSLMODE'] = self.profile['sslmode']
        return env

    def dump_stream(self, database, table=None):
        cmd = ['pg_dump', '-h', self.profile['host'], '-p', str(self.profile['port']),
               '-U', self.profile['user'], '--no-owner', '--no-privileges']
        if table:
            cmd.extend(['-t', table])
        cmd.append(database)
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self._cli_env(),
            bufsize=64 * 1024
        )

        first_chunk = proc.stdout.read(64 * 1024)
        if not first_chunk:
            proc.wait()
            if proc.returncode != 0:
                err = proc.stderr.read().decode('utf-8', errors='replace').strip()
                raise RuntimeError(f"pg_dump failed: {err}")

        def generate():
            try:
                if first_chunk:
                    yield first_chunk
                while True:
                    chunk = proc.stdout.read(64 * 1024)
                    if not chunk:
                        break
                    yield chunk

                proc.stdout.close()
                proc.wait()
                if proc.returncode != 0:
                    err = proc.stderr.read().decode('utf-8', errors='replace').strip()
                    yield f"\n\n-- ERROR: pg_dump exited with error code {proc.returncode}:\n-- {err}\n".encode('utf-8')
            except GeneratorExit:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise
            finally:
                try:
                    proc.stdout.close()
                except Exception:
                    pass
                try:
                    proc.stderr.close()
                except Exception:
                    pass
                if proc.poll() is None:
                    proc.terminate()

        return generate()

    def dump_command(self, database, path):
        cmd = ['pg_dump', '-h', self.profile['host'], '-p', str(self.profile['port']),
               '-U', self.profile['user'], '--no-owner', '--no-privileges', database]
        with open(path, 'w', encoding='utf-8') as output:
            subprocess.run(cmd, stdout=output, check=True, stderr=subprocess.PIPE, env=self._cli_env())

    def import_command(self, database, path):
        cmd = ['psql', '-X', '-v', 'ON_ERROR_STOP=1', '-h', self.profile['host'],
               '-p', str(self.profile['port']), '-U', self.profile['user'], '-d', database]
        with open(path, encoding='utf-8') as source:
            subprocess.run(cmd, stdin=source, check=True, stderr=subprocess.PIPE, env=self._cli_env())

    def explain_query(self, conn, query):
        clean_query = query.strip().rstrip(';')
        cursor = conn.cursor()
        try:
            cursor.execute(f"EXPLAIN (FORMAT JSON, VERBOSE) {clean_query}")
            row = cursor.fetchone()
            val = list(row.values())[0] if isinstance(row, dict) else row[0]
            if isinstance(val, str):
                import json
                return json.loads(val)
            return val
        except Exception:
            cursor.execute(f"EXPLAIN {clean_query}")
            return cursor.fetchall()
