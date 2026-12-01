"""
Catalog loading + retrieval tools (CSV -> SQLite, generic `where` filters, aggregates).
Copied from the original ../bosch_agent.py so that framework/ is fully standalone.
"""
import re
import json
import sqlite3
import difflib
from pathlib import Path
import pandas as pd
from collections import Counter
from typing import Optional, Any, Dict, List, Tuple


class DataLoader:
    def __init__(self, csv_path: str, db_path: str = "bosch_catalog.db"):
        self.csv_path = csv_path
        self.db_path = db_path
        self.conn = None

    def load_and_prepare(self):
        """Rebuild the derived SQLite index from the CSV source of truth."""
        csv_file = Path(self.csv_path)
        if not csv_file.exists():
            raise FileNotFoundError(f"Catalog CSV not found: {csv_file.resolve()}")
        print(f"[1/5] Loading source CSV: {csv_file.resolve()}")
        df = pd.read_csv(csv_file)
        required = {"model_number", "product_name", "status", "technical_specs"}
        missing = sorted(required - set(df.columns))
        if missing:
            raise ValueError(f"Catalog CSV is missing required columns: {', '.join(missing)}")
        if df["model_number"].isna().any() or df["model_number"].duplicated().any():
            raise ValueError("Catalog CSV must have a non-empty, unique model_number for every row")
        print(f"  ✓ Loaded {len(df)} products, {len(df.columns)} columns")

        # Clean data: keep numeric columns numeric (so SQL comparisons like
        # "voltage_v = 18" and "msrp_usd <= 300" work), and only blank-fill the
        # text columns. A blanket df.fillna("") on the whole frame would silently
        # cast every numeric column to string, breaking all numeric filtering.
        numeric_cols = ["voltage_v", "msrp_usd", "weight_lbs", "avg_rating", "review_count"]
        for col in numeric_cols:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")

        text_cols = [c for c in df.columns if c not in numeric_cols]
        df[text_cols] = df[text_cols].fillna("")

        # Connect to SQLite
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row

        # Create table
        print("[2/5] Creating SQLite database...")
        df.to_sql("products", self.conn, if_exists="replace", index=False)

        # Create indices for common queries
        print("[3/5] Creating indices...")
        indices = [
            ("idx_model", "model_number"),
            ("idx_status", "status"),
            ("idx_voltage", "voltage_v"),
            ("idx_brand", "brand"),
            ("idx_category", "category"),
            ("idx_price", "msrp_usd"),
            ("idx_compatible", "compatible_with"),
        ]
        for idx_name, col in indices:
            try:
                self.conn.execute(f"CREATE INDEX IF NOT EXISTS {idx_name} ON products({col})")
            except:
                pass
        self.conn.commit()

        print(f"  ✓ Database ready at {self.db_path}")
        return self.conn


class ProductTools:
    # Friendly names the model/user might use -> real column names
    FIELD_ALIASES = {
        "country": "country_of_origin", "origin": "country_of_origin", "made_in": "country_of_origin",
        "price": "msrp_usd", "msrp": "msrp_usd", "cost": "msrp_usd",
        "weight": "weight_lbs", "rating": "avg_rating", "reviews": "review_count",
        "voltage": "voltage_v", "platform": "battery_platform", "motor": "motor_type",
        "type": "product_type", "line": "product_line", "launch": "launch_date",
        "discontinued": "discontinued_date", "model": "model_number", "name": "product_name",
        "retailer": "available_at", "retailers": "available_at", "sold_at": "available_at",
        "certification": "certifications", "dimensions": "dimensions_in",
        "compatible": "compatible_with", "updated": "last_updated",
    }

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self._columns_cache = None
        self._spec_keys_cache = None
        self._model_index = None

    # ---- model numbers: tolerant lookup (case / dashes / spaces), suggestions, detection in text
    @staticmethod
    def norm_model(m) -> str:
        return re.sub(r"[^A-Z0-9]", "", str(m).upper())

    def model_index(self) -> Dict[str, str]:
        """normalised model number -> real model number"""
        if self._model_index is None:
            self._model_index = {self.norm_model(m): m for (m,) in self.conn.execute("SELECT model_number FROM products")}
        return self._model_index

    def resolve_model(self, m) -> Optional[str]:
        """'gsr18v535cn' / 'GSR18V 535CN' -> 'GSR18V-535CN'. None if no such model."""
        if not m:
            return None
        return self.model_index().get(self.norm_model(m))

    def suggest_models(self, m, n: int = 3) -> List[str]:
        idx = self.model_index()
        return [idx[k] for k in difflib.get_close_matches(self.norm_model(m), list(idx), n=n, cutoff=0.75)]

    def models_in(self, text: str) -> set:
        """Real catalog model numbers mentioned anywhere in a piece of text."""
        idx, found = self.model_index(), set()
        for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-/]{2,}", str(text or "")):
            for t in (tok, tok.rstrip("-/")):
                n = self.norm_model(t)
                if any(ch.isdigit() for ch in n) and any(ch.isalpha() for ch in n) and n in idx:
                    found.add(idx[n])
        return found

    # ---- keyword helper: singular form so 'jackets' matches 'Jacket' (C)
    @staticmethod
    def stem(word: str) -> str:
        w = word.strip()
        lw = w.lower()
        if len(lw) < 4 or lw in ("series", "species", "glass", "press", "plus", "less"):
            return w
        if lw.endswith("ies"):
            return w[:-3] + "y"
        if lw.endswith(("sses", "shes", "ches", "xes", "zes")):
            return w[:-2]
        if lw.endswith("s") and not lw.endswith(("ss", "us", "is")):
            return w[:-1]
        return w

    # ---- schema discovery -------------------------------------------------
    def columns(self) -> List[str]:
        if self._columns_cache is None:
            self._columns_cache = [r[1] for r in self.conn.execute("PRAGMA table_info(products)")]
        return self._columns_cache

    def spec_keys(self) -> Dict[str, int]:
        """Every key that appears inside technical_specs JSON -> number of products having it."""
        if self._spec_keys_cache is None:
            c = Counter()
            for (v,) in self.conn.execute("SELECT technical_specs FROM products"):
                try:
                    c.update(json.loads(v).keys())
                except Exception:
                    pass
            self._spec_keys_cache = dict(c)
        return self._spec_keys_cache

    def resolve_field(self, name: str) -> str:
        """Map a user/model-supplied field name to a real column or technical_specs key
        (case/space/hyphen-insensitive, with aliases). Raises ValueError with suggestions."""
        raw = str(name).strip()
        norm = re.sub(r"[\s\-]+", "_", raw.lower())
        cols = {c.lower(): c for c in self.columns()}
        specs = {k.lower(): k for k in self.spec_keys()}
        for table in (cols, specs):
            if norm in table:
                return table[norm]
        if norm in self.FIELD_ALIASES:
            return self.FIELD_ALIASES[norm]
        pool = list(cols) + list(specs)
        close = difflib.get_close_matches(norm, pool, n=5, cutoff=0.5)
        raise ValueError(f"Unknown field '{raw}'. Closest valid fields: {close or 'none'}. "
                         f"Call list_fields to see every column and spec key.")

    # ---- value helpers ------------------------------------------------------
    @staticmethod
    def to_num(v) -> Optional[float]:
        """Number from int/float or strings like '12', '3/8', '1-3/8', '2-9/16'. None if not numeric."""
        if v is None or isinstance(v, bool):
            return None
        if isinstance(v, (int, float)):
            return float(v)
        t = str(v).strip()
        try:
            return float(t)
        except ValueError:
            pass
        m = re.fullmatch(r"(?:(\d+)[\s-])?(\d+)/(\d+)", t)
        if m and int(m.group(3)):
            return float(m.group(1) or 0) + int(m.group(2)) / int(m.group(3))
        return None

    @staticmethod
    def _as_bool(x) -> Optional[bool]:
        if isinstance(x, bool):
            return x
        if isinstance(x, str):
            t = x.strip().lower()
            if t in ("yes", "true", "y", "1"):
                return True
            if t in ("no", "false", "n", "0"):
                return False
        return None

    def get_field(self, row: Dict, field: str) -> Any:
        """Value of a real column, or of a key inside the row's technical_specs JSON."""
        if field in row:
            v = row[field]
            return None if (v is None or v == "" or (isinstance(v, float) and v != v)) else v
        return self._safe_json_extract(row.get("technical_specs", ""), field)

    OP_ALIASES = {
        ">=": "gte", "=>": "gte", "ge": "gte", "greater_or_equal": "gte", "at_least": "gte", "min": "gte",
        "<=": "lte", "=<": "lte", "le": "lte", "less_or_equal": "lte", "at_most": "lte", "max": "lte",
        ">": "gt", "greater_than": "gt", "after": "gt", "above": "gt", "<": "lt", "less_than": "lt",
        "before": "lt", "below": "lt", "=": "eq", "==": "eq", "equals": "eq", "is": "eq", "equal": "eq",
        "!=": "ne", "<>": "ne", "not_equal": "ne", "not_equals": "ne", "isnt": "ne",
        "like": "contains", "includes": "contains", "has": "contains", "not_like": "not_contains",
        "is_not_null": "not_null", "is_empty": "is_null", "null": "is_null",
    }
    VALID_OPS = {"eq", "ne", "gt", "gte", "lt", "lte", "contains", "not_contains", "in", "is_null", "not_null"}

    def norm_op(self, op) -> str:
        o = str(op or "eq").strip().lower().replace(" ", "_")
        o = self.OP_ALIASES.get(o, o)
        if o not in self.VALID_OPS:
            raise ValueError(f"Unknown operator '{op}'. Valid operators: {sorted(self.VALID_OPS)}.")
        return o

    def _match(self, actual, op: str, value) -> bool:
        op = self.norm_op(op)
        if op in ("is_null", "missing"):
            return actual is None
        if op in ("not_null", "exists"):
            return actual is not None
        if actual is None:
            return op in ("ne", "not_contains")
        if op == "in":
            vals = value if isinstance(value, list) else [x.strip() for x in str(value).split(",")]
            return any(self._match(actual, "eq", x) for x in vals)
        if op in ("gt", "gte", "lt", "lte"):
            a, b = self.to_num(actual), self.to_num(value)
            if a is None or b is None:
                a, b = str(actual), str(value)  # ISO dates compare correctly as strings
                if not re.match(r"^\d{4}", a) or not re.match(r"^\d{4}", b):
                    return False
            return {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]
        if op in ("contains", "not_contains"):
            hit = str(value).lower() in str(actual).lower()
            return hit if op == "contains" else not hit
        # eq / ne
        ab, vb = self._as_bool(actual), self._as_bool(value)
        if isinstance(actual, bool) or (ab is not None and vb is not None):
            eq = (ab == vb)
        else:
            an, vn = self.to_num(actual), self.to_num(value)
            if an is not None and vn is not None:
                eq = abs(an - vn) < 1e-9
            else:
                a, v = str(actual).strip().lower(), str(value).strip().lower()
                parts = [x.strip() for x in re.split(r"[|,]", a)]  # list-like fields (retailers, certs)
                eq = (a == v) or (v in parts)
        return eq if op == "eq" else not eq

    def apply_where(self, results: List[Dict], where: List[Dict]) -> List[Dict]:
        """Filter rows by a list of {field, op, value}. field may be ANY column or ANY
        technical_specs key. ops: eq, ne, gt, gte, lt, lte, contains, not_contains, in,
        is_null, not_null. Conditions are ANDed."""
        for cond in where or []:
            field = self.resolve_field(cond.get("field", ""))
            op, value = cond.get("op", "eq"), cond.get("value")
            results = [r for r in results if self._match(self.get_field(r, field), op, value)]
        return results

    def _safe_json_extract(self, json_str: str, key: str) -> Any:
        """Safely extract from JSON spec"""
        if not json_str:
            return None
        try:
            data = json.loads(json_str)
            return data.get(key)
        except:
            return None

    def search_products(self, query: str, filters: Dict = None, where: List[Dict] = None) -> List[Dict]:
        """
        Search products by name/model and optional filters
        Filters: voltage, price_max, status, brand, category
        """
        # (A) If the query names real model numbers, return exactly those products - across ALL
        # statuses. Otherwise a substring keyword match on 'GSR18V-80B' returns 'GSR18V-80B15'
        # (a different product) while the real, discontinued 80B is hidden by the Active default.
        exact = [m for tok in (query or "").split() if (m := self.resolve_model(tok))]
        exact = list(dict.fromkeys(exact))
        if exact and not any(v is not None for v in (filters or {}).values()) and not where:
            return [p for m in exact if (p := self.get_product_by_model(m))]
        if exact:
            # An exact model lookup must not bypass additional constraints. Keep the
            # exact IDs as a filter, then run all supplied filters against those rows.
            query = ""
            filters = dict(filters or {})
            filters["status"] = None  # named model lookups include discontinued records
            where = list(where or []) + [{"field": "model_number", "op": "in", "value": exact}]

        sql = "SELECT * FROM products WHERE 1=1"
        params = []

        # Keyword search - match each significant word independently (AND across words,
        # OR across columns) rather than one literal multi-word phrase. A phrase match
        # breaks on any reordering/punctuation difference from the catalog text (e.g.
        # "Bosch 18V drill" never appears verbatim since brand is a separate column;
        # "green beam laser" misses "Green-Beam" over a hyphen; "18V heated jacket" misses
        # "18V Women's Heated Jacket" over the inserted word) - all of which are common.
        # Note: deliberately matches only structured/title fields, not long_description -
        # free-text descriptions mention unrelated things in passing (e.g. a battery's
        # description says it "powers Bosch 18V drills"), which would otherwise pull
        # batteries into a search for drills.
        if query:
            words = [self.stem(w) for w in query.split() if w.strip()]  # (C) plural -> singular
            for word in words:
                sql += (" AND (product_name LIKE ? OR model_number LIKE ?"
                        " OR brand LIKE ? OR category LIKE ? OR subcategory LIKE ? OR product_type LIKE ?)")
                term = f"%{word}%"
                params.extend([term] * 6)

        # Filters
        if filters:
            if filters.get("voltage") is not None:
                sql += " AND voltage_v = ?"
                params.append(filters["voltage"])
            if filters.get("price_max") is not None:
                sql += " AND msrp_usd <= ?"
                params.append(filters["price_max"])
            if filters.get("status"):
                sql += " AND status = ?"
                params.append(filters["status"])
            if filters.get("brand"):
                sql += " AND brand = ?"
                params.append(filters["brand"])
            if filters.get("category"):
                # Match against category, subcategory, AND product_type since the user's
                # phrasing ("impact wrench") often lands in subcategory/product_type rather
                # than the broader top-level category column ("Power Tools").
                sql += " AND (category LIKE ? OR subcategory LIKE ? OR product_type LIKE ?)"
                term = f"%{filters['category']}%"
                params.extend([term, term, term])
            if filters.get("battery_included") is not None:
                sql += " AND battery_included = ?"
                params.append("Yes" if filters["battery_included"] else "No")
            if filters.get("motor_type"):
                sql += " AND motor_type = ?"
                params.append(filters["motor_type"])

        # Execute
        cursor = self.conn.execute(sql, params)
        results = [dict(row) for row in cursor.fetchall()]

        # Post-process for numeric spec filtering (JSON keys vary by category, so we
        # check every known key name we care about rather than one fixed key).
        if filters:
            if filters.get("min_fastening_torque_ft_lbs") is not None:
                threshold = filters["min_fastening_torque_ft_lbs"]
                results = [r for r in results
                           if (v := self._safe_json_extract(r.get("technical_specs", ""), "max_fastening_torque_ft_lbs")) is not None
                           and v >= threshold]

            if filters.get("min_nut_busting_torque_ft_lbs") is not None:
                threshold = filters["min_nut_busting_torque_ft_lbs"]
                results = [r for r in results
                           if (v := self._safe_json_extract(r.get("technical_specs", ""), "nut_busting_torque_ft_lbs")) is not None
                           and v >= threshold]

            if filters.get("min_working_range_ft") is not None:
                # Line/cross-line lasers use "working_range_ft"; Laser Distance Measures use
                # a plain "range_ft" instead - check both so either product type matches.
                threshold = filters["min_working_range_ft"]
                def _range_ok(specs_json):
                    v = self._safe_json_extract(specs_json, "working_range_ft")
                    if v is None:
                        v = self._safe_json_extract(specs_json, "range_ft")
                    return v is not None and v >= threshold
                results = [r for r in results if _range_ok(r.get("technical_specs", ""))]

            if filters.get("beam_color"):
                color = filters["beam_color"].lower()
                results = [r for r in results
                           if str(self._safe_json_extract(r.get("technical_specs", ""), "beam_color") or "").lower() == color]

            if filters.get("min_battery_capacity_ah") is not None:
                threshold = filters["min_battery_capacity_ah"]
                results = [r for r in results
                           if (v := self._safe_json_extract(r.get("technical_specs", ""), "capacity_ah")) is not None
                           and v >= threshold]

            # Apparel variants (heated jackets etc.) store fit/size/color in technical_specs
            # (e.g. {"size": "M", "fit": "Women's", "color": "Black"}) rather than as separate
            # columns - match these exactly rather than relying on free-text search, since
            # "medium" never appears in the catalog text (it's abbreviated to "M").
            if filters.get("fit"):
                fit = filters["fit"].lower()
                results = [r for r in results
                           if str(self._safe_json_extract(r.get("technical_specs", ""), "fit") or "").lower() == fit]

            if filters.get("size"):
                size = filters["size"].lower()
                results = [r for r in results
                           if str(self._safe_json_extract(r.get("technical_specs", ""), "size") or "").lower() == size]

            if filters.get("color"):
                color = filters["color"].lower()
                results = [r for r in results
                           if str(self._safe_json_extract(r.get("technical_specs", ""), "color") or "").lower() == color]

        if where:
            results = self.apply_where(results, where)

        return results

    def aggregate(self, group_by: str = None, metric: str = "count", metric_field: str = None,
                  query: str = "", where: List[Dict] = None, status: str = None) -> Dict:
        """Count / group / avg / min / max / sum over ANY field, over the WHOLE matching set
        (not just the few rows shown in a search result)."""
        rows = self.search_products(query=query, filters={"status": status} if status else {}, where=where)
        out = {"total": len(rows), "group_by": None, "groups": [], "metric": metric, "metric_field": None}
        if status is None and rows:
            out["by_status"] = dict(Counter(r["status"] for r in rows))
        gfield = self.resolve_field(group_by) if group_by else None
        mfield = self.resolve_field(metric_field) if metric_field else None
        out["group_by"], out["metric_field"] = gfield, mfield

        def reduce(rs):
            if metric == "count" or not mfield:
                return len(rs)
            nums = [n for r in rs if (n := self.to_num(self.get_field(r, mfield))) is not None]
            if not nums:
                return None
            return round({"avg": sum(nums) / len(nums), "min": min(nums), "max": max(nums), "sum": sum(nums)}[metric], 2)

        if gfield:
            buckets: Dict[str, List[Dict]] = {}
            for r in rows:
                v = self.get_field(r, gfield)
                # list-like fields (retailers, certifications): count each item separately
                items = [x.strip() for x in re.split(r"[|,]", v)] if isinstance(v, str) and gfield in ("available_at", "certifications") else [v]
                for it in items:
                    buckets.setdefault("(none)" if it in (None, "") else str(it), []).append(r)
            out["groups"] = sorted(((k, len(rs), reduce(rs)) for k, rs in buckets.items()), key=lambda x: -x[1])
        else:
            out["value"] = reduce(rows)
            if metric in ("min", "max") and mfield:
                scored = [(n, r) for r in rows if (n := self.to_num(self.get_field(r, mfield))) is not None]
                scored.sort(key=lambda x: x[0], reverse=(metric == "max"))
                out["extremes"] = [(r["model_number"], r["product_name"], r["status"], n) for n, r in scored[:3]]
        return out

    def diagnose_where(self, query: str, filters: Dict, where: List[Dict]) -> str:
        """When a search/aggregate returns nothing, find the FIRST condition that wipes out the
        results and show what values that field really holds - so the model can correct a wrong
        guess (e.g. category contains 'jacket' when the category is actually 'Jobsite Apparel')
        instead of wrongly concluding that nothing exists."""
        rows = self.search_products(query=query, filters=filters)
        if not rows:
            return "The keyword/status/named filters alone already match nothing."
        for cond in where or []:
            field = self.resolve_field(cond.get("field", ""))
            nxt = [r for r in rows if self._match(self.get_field(r, field), cond.get("op", "eq"), cond.get("value"))]
            if not nxt:
                vals = Counter(str(v) for r in rows if (v := self.get_field(r, field)) is not None)
                top = ", ".join(f"{k} ({n})" for k, n in vals.most_common(10))
                return (f"The condition {field} {cond.get('op', 'eq')} {cond.get('value')!r} matched 0 of the {len(rows)} "
                        f"rows that passed the earlier conditions. Actual values of '{field}' there: {top or 'all empty'}. "
                        f"Do not conclude nothing exists - retry with a correct field/value (the 'query' keyword also "
                        f"searches name, type and category).")
        return ""

    def diagnose_query(self, query: str, filters: Dict) -> str:
        """Keyword search found nothing: say which keyword(s) match nothing, or that the
        non-keyword filters alone already exclude everything."""
        if not self.search_products("", filters):
            return "The filters alone (without the keyword) already match nothing."
        dead = [w for w in (query or "").split() if not self.search_products(w, filters)]
        if dead:
            return (f"The keyword(s) {dead} match no product name/type/category under these filters. "
                    f"Retry without them or with a different word (e.g. a product type such as 'drill', 'laser', 'jacket').")
        return "Each keyword matches something on its own, but not all of them together - try fewer keywords."

    def get_product_by_model(self, model_number: str) -> Optional[Dict]:
        """Get a product by model number, preferring a direct case-insensitive SQL hit.

        The direct lookup avoids intermittent misses when the normalized in-memory
        alias index is stale or a near-duplicate model shares its normalized form.
        The index remains a fallback for inputs that omit punctuation.
        """
        if not model_number:
            return None
        exact = self.conn.execute(
            "SELECT * FROM products WHERE model_number = ? COLLATE NOCASE LIMIT 1",
            [str(model_number).strip()],
        ).fetchone()
        if exact:
            return dict(exact)
        real = self.resolve_model(model_number)
        if not real:
            return None
        row = self.conn.execute("SELECT * FROM products WHERE model_number = ?", [real]).fetchone()
        return dict(row) if row else None

    def compare_products(self, model1: str, model2: str) -> Dict:
        """Compare two products"""
        p1 = self.get_product_by_model(model1)
        p2 = self.get_product_by_model(model2)

        if not p1 or not p2:
            return {"error": "One or both products not found"}

        return {
            "model1": p1,
            "model2": p2,
            "differences": {
                "price": f"${p1['msrp_usd']} vs ${p2['msrp_usd']}",
                "type": f"{p1['product_type']} vs {p2['product_type']}",
                "kit_type": f"{p1.get('whats_in_the_box', 'N/A')} vs {p2.get('whats_in_the_box', 'N/A')}",
            }
        }

    def find_compatible_accessories(self, interface: str) -> List[Dict]:
        """Find accessories/blades compatible with an interface (e.g., 'StarlockPlus').
        Oscillating blades carry explicit boolean fields in technical_specs
        (fits_starlock_tools / fits_starlockplus_tools / fits_starlockmax_tools) - prefer
        those exact flags when present, since they're authoritative. Fall back to a text
        match on `compatible_with` for accessory types that don't have those boolean fields
        (e.g. router bits, hole saws). Always restricted to category='Accessories' so this
        returns the actual accessories, not the tools that also mention the interface in
        their own compatible_with text."""
        cursor = self.conn.execute(
            "SELECT * FROM products WHERE category = 'Accessories' AND status = 'Active'"
        )
        candidates = [dict(row) for row in cursor.fetchall()]

        bool_key = f"fits_{interface.lower()}_tools"
        results = []
        for r in candidates:
            specs = r.get("technical_specs", "")
            flag = self._safe_json_extract(specs, bool_key)
            if flag is True:
                results.append(r)
            elif flag is None and interface.lower() in str(r.get("compatible_with", "")).lower():
                results.append(r)

        return results

    def find_compatible_batteries(self, battery_platform: str) -> List[Dict]:
        """Find battery products for a given platform (e.g., 'Bosch 18V').
        Batteries carry the platform in `battery_platform`, not `compatible_with`. Must
        restrict to subcategory='Batteries' specifically - the top-level category
        ('Batteries & Chargers') also covers Chargers and Starter Kits, which would
        otherwise get returned alongside the actual batteries."""
        cursor = self.conn.execute(
            """SELECT * FROM products
               WHERE battery_platform LIKE ?
                 AND subcategory = 'Batteries'
                 AND status = 'Active'""",
            [f"%{battery_platform}%"]
        )
        return [dict(row) for row in cursor.fetchall()]

    def find_replacement(self, model_number: str) -> Optional[Dict]:
        """Find replacement for discontinued product"""
        product = self.get_product_by_model(model_number)

        if not product:
            return None

        replacement_model = product["replacement_model"]
        if not replacement_model:
            return {"error": "No replacement found"}

        return self.get_product_by_model(replacement_model)

    def find_retailers(self, model_number: str) -> List[str]:
        """Find retailers for a product"""
        row = self.get_product_by_model(model_number)
        if row and row["available_at"]:
            # Split by pipe delimiter
            return [r.strip() for r in row["available_at"].split("|")]
        return []
