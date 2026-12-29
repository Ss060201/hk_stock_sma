import streamlit as st
import streamlit.components.v1 as components
import yfinance as yf
import pandas as pd
import numpy as np
import plotly.graph_objects as go
from datetime import datetime, timedelta
import requests
import firebase_admin
from firebase_admin import credentials, firestore
import json
import logging
import os
import time as _time_mod
import random as _rand_mod
import shutil
import tempfile
import zipfile
from pathlib import Path
from tempfile import gettempdir
from typing import Dict, Any, Optional, List, Tuple
from firebase_admin.exceptions import FirebaseError
from streamlit.errors import StreamlitSecretNotFoundError
from providers import build_default_share_base_provider
from turnover_utils import (
    TURNOVER_STATUS_CALCULATED,
    apply_turnover_rate,
    build_tor_amp_diagnostics,
    compute_safe_amplitude,
)
from avg_overview import (
    AMP_DISPLAY_FORMAT,
    TTOR_DISPLAY_FORMAT,
    TTOR_HISTORY_COLUMNS,
    TUR_DISPLAY_FORMAT,
    add_ttor_history_columns,
    calculate_avg_overview_metrics,
    format_cp_display,
    render_avg_overview_table,
    render_trigger_signal_list,
)
from ticker_utils import (
    hk_ticker_storage_aliases,
    normalize_hk_code,
    remove_hk_symbol_from_mapping,
    to_yahoo_hk_ticker,
)
from trend_utils import (
    DOWNTREND_FACTORS,
    UPTREND_FACTORS,
    calculate_d17_series,
    is_d17_triggered,
)
from williams_data import (
    clear_williams_cache,
    get_williams_hourly_batch,
)
from williams_signals import render_live_williams_data_list
from watchlist_storage import (
    delete_watchlist_symbol,
    get_watchlist_from_firestore,
    save_watchlist_symbol,
)

# ===== [改动1] 移动端优化工具提前导入 + 立刻 setup_page（解决全黑卡頓：先顯示頁面骨架，再背景加載數據）=====
_MOBILE_SETUP_OK_M = False
try:
    from mobile_optimizer import (
        setup_page,
        action_buttons,
        responsive_cols,
        responsive_table,
        responsive_chart,
        init_mobile_optimizer,
    )

    setup_page(
        title="港股 SMA 矩陣 v9.7",
        icon="📈",
        layout="auto",
        initial_sidebar_state="auto",
    )
    optimizer = init_mobile_optimizer()
    is_mobile = st.session_state.get("is_mobile", False)
    _MOBILE_SETUP_OK_M = True
except Exception as _mobile_opt_exc:
    import logging as _l_mob
    _l_mob.getLogger(__name__).warning("mobile_optimizer import/setup failed, fallback native: %s", _mobile_opt_exc)
    setup_page = None
    optimizer = None
    is_mobile = False
    # ☢️ 卡死修復 1：fallback 也不要再呼叫 st.set_page_config（如果 setup_page 內部已呼過，這裡重呼直接 exception → 黑頁 Stop 永遠亮）
    try:
        st.set_page_config(page_title="港股 SMA 矩陣 v9.7", page_icon="📈", layout="centered", initial_sidebar_state="auto")
        _MOBILE_SETUP_OK_M = True
    except Exception as _e_spc:
        _l_mob.getLogger(__name__).warning("st.set_page_config duplicate call skipped: %s", _e_spc)
        _MOBILE_SETUP_OK_M = True  # 就算重覆呼叫也當成功（Streamlit 已有第一個 call 的 config）

# --- Optional async SQLite cache layer (graceful degrade if module missing) ---
_CACHE_LAYER_OK_M = False
_get_cached_ohlcv_m = None
_request_async_fetch_m = None
_upsert_ohlcv_m = None
_get_queue_depth_m = None
_get_all_cache_stats_m = None
_ensure_cache_schema_m = None
_get_cache_db_path_m = None
_list_cached_symbols_m = None
_get_stat_m = None
_set_stat_m = None
_upsert_watchlist_symbol_m = None
_delete_watchlist_symbol_m = None
_list_watchlist_symbols_m = None
_replace_cache_database_preserving_watchlist_m = None

# --- Route 0 / 0.5 國內 CDN：腾讯 Tencent qt.gtimg.cn + 東方財富 Eastmoney push2his（手機版之前完全沒加，導致總覽 Yahoo 401 就全滅）---
_NATIVE_TENCENT_OK_M = False
_NATIVE_EASTMONEY_OK_M = False
_native_tencent_download_m = None
_native_eastmoney_download_m = None
try:
    from data_ingest_stack import _native_tencent_download as _native_tencent_download_m_tmp
    from data_ingest_stack import _native_eastmoney_download as _native_eastmoney_download_m_tmp
    if callable(_native_tencent_download_m_tmp):
        _native_tencent_download_m = _native_tencent_download_m_tmp
        _NATIVE_TENCENT_OK_M = True
    if callable(_native_eastmoney_download_m_tmp):
        _native_eastmoney_download_m = _native_eastmoney_download_m_tmp
        _NATIVE_EASTMONEY_OK_M = True
except Exception as _e_cdn_import:
    import logging as _lg_cdn
    _lg_cdn.getLogger(__name__).warning("Mobile CDN imports (Tencent/Eastmoney) unavailable: %s", _e_cdn_import)
    _NATIVE_TENCENT_OK_M = False
    _NATIVE_EASTMONEY_OK_M = False

_ARTIFACT_SYNC_OK_M = False
_ARTIFACT_LAST_SYNC_TS_M = ""
_ARTIFACT_CACHED_N_M = 0
_ARTIFACT_LAST_ERROR_M = ""

_GH_OWNER_M = "Ss060201"
_GH_REPO_M = "hk_stock_sma"
_GH_ARTIFACT_NAME_M = "ohlcv-cache-artifact-v5"
_A1_SYNC_TTL_SEC_M = 9 * 60
_A1_MIN_VALID_CACHED_M = 5

# ==================================== [手機 Session KeyError 鏡像修復（桌面 L6256 同款防線）] ====================================
# 手機版目前載入流程 L1995 init → L2211 current_code 直接 attribute 讀取 → 和桌面 L6256 完全同樣死法
# → 直接鏡像桌面：① setup_page 後立即全域補 key；② _ss_get_safe_m / _ss_set_safe_m 守門員；③ L2211 區 safe-read
import datetime as _ss_guard_dt_mod_m
_SS_REQUIRED_DEFAULTS_M: dict = {
    "ref_date": _ss_guard_dt_mod_m.date.today(),
    "current_view": "",
}
try:
    for _k_m, _v_m in _SS_REQUIRED_DEFAULTS_M.items():
        try:
            if _k_m not in st.session_state:
                try:
                    st.session_state[_k_m] = _v_m
                except Exception:
                    try:
                        setattr(st.session_state, _k_m, _v_m)
                    except Exception:
                        pass
        except Exception:
            try:
                _has_k_m = bool(_k_m in st.session_state)
            except Exception:
                _has_k_m = False
            if not _has_k_m:
                try:
                    st.session_state[_k_m] = _v_m
                except Exception:
                    pass
except Exception:
    try:
        for _k2_m, _v2_m in _SS_REQUIRED_DEFAULTS_M.items():
            try:
                st.session_state[_k2_m] = _v2_m
            except Exception:
                pass
    except Exception:
        pass


def _ss_get_safe_m(key: str, default=None):
    try:
        if key in st.session_state:
            try:
                v = st.session_state[key]
            except Exception:
                try:
                    v = getattr(st.session_state, key, default)
                except Exception:
                    v = default
            return default if (v is None and default is not None) else v
    except Exception:
        try:
            return getattr(st.session_state, key, default)
        except Exception:
            return default


def _ss_set_safe_m(key: str, value) -> bool:
    ok = False
    try:
        try:
            st.session_state[key] = value
            ok = True
        except Exception:
            try:
                setattr(st.session_state, key, value)
                ok = True
            except Exception:
                ok = False
    except Exception:
        ok = False
    return ok


def _a1_read_gh_token_m() -> Optional[str]:
    for k in ("GH_PAT", "GITHUB_TOKEN"):
        v = os.environ.get(k)
        if v and str(v).strip():
            return str(v).strip()
    try:
        for k in ("GH_PAT", "GITHUB_TOKEN"):
            try:
                v = st.secrets.get(k) if hasattr(st, "secrets") else None
            except StreamlitSecretNotFoundError:
                v = None
            if v and str(v).strip():
                return str(v).strip()
    except Exception:
        pass
    return None


def _a1_fetch_latest_artifact_impl_m(gh_token: str) -> Tuple[bool, str, int, str]:
    log = logging.getLogger(__name__)
    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "hk-stock-sma-a1-sync/1.0-mobile",
    }
    tmp_dir = tempfile.mkdtemp(prefix="a1m_artifact_")
    try:
        list_url = (
            f"https://api.github.com/repos/{_GH_OWNER_M}/{_GH_REPO_M}/actions/artifacts"
            f"?name={requests.utils.quote(_GH_ARTIFACT_NAME_M)}&per_page=1"
        )
        r1 = requests.get(list_url, headers=headers, timeout=12, allow_redirects=True)
        if r1.status_code != 200:
            return False, "", 0, f"artifact_list HTTP {r1.status_code}"
        try:
            j1 = r1.json()
        except Exception:
            return False, "", 0, "artifact_list json parse failed"
        arts = j1.get("artifacts") or []
        if not arts:
            return False, "", 0, f"no artifact named {_GH_ARTIFACT_NAME_M}"
        dl_url = arts[0].get("archive_download_url")
        if not dl_url:
            return False, "", 0, "missing archive_download_url"
        r2 = requests.get(dl_url, headers=headers, timeout=25, allow_redirects=True, stream=True)
        if r2.status_code != 200:
            return False, "", 0, f"artifact_download HTTP {r2.status_code}"
        zip_path = os.path.join(tmp_dir, "a1m_artifact.zip")
        with open(zip_path, "wb") as fz:
            for chunk in r2.iter_content(chunk_size=64 * 1024):
                if chunk:
                    fz.write(chunk)
        if os.path.getsize(zip_path) < 20 * 1024:
            return False, "", 0, "artifact zip too small (<20KB)"
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                names = zf.namelist()
                target = None
                for n in names:
                    base = os.path.basename(n)
                    if base == "ohlcv_cache.sqlite" and not n.endswith("/"):
                        target = n
                        break
                if target is None:
                    return False, "", 0, "zip missing ohlcv_cache.sqlite"
                zf.extract(target, tmp_dir)
                tmp_db_path = os.path.join(tmp_dir, target)
        except zipfile.BadZipFile:
            return False, "", 0, "bad zip file"
        except Exception as e:
            return False, "", 0, f"zip extract error: {type(e).__name__}"
        if os.path.getsize(tmp_db_path) < 50 * 1024:
            return False, "", 0, "sqlite too small (<50KB)"
        try:
            if _ensure_cache_schema_m is not None:
                _ensure_cache_schema_m(tmp_db_path)
        except Exception as e:
            return False, "", 0, f"ensure_schema error: {type(e).__name__}"
        valid_n = 0
        try:
            if _list_cached_symbols_m is not None:
                rows = _list_cached_symbols_m(db_path=tmp_db_path, limit=500)
                for r in rows:
                    if (r.get("rows") or 0) >= 100 and r.get("last_valid_close") is not None and r.get("last_trade_date"):
                        valid_n += 1
        except Exception:
            valid_n = 0
        if valid_n < _A1_MIN_VALID_CACHED_M:
            return False, "", valid_n, f"valid cached below threshold ({valid_n} < {_A1_MIN_VALID_CACHED_M})"
        final_db_path = _get_cache_db_path_m() if _get_cache_db_path_m is not None else None
        if not final_db_path:
            return False, "", valid_n, "get_cache_db_path not available"
        try:
            if (
                os.path.exists(final_db_path)
                and _list_watchlist_symbols_m is not None
                and _upsert_watchlist_symbol_m is not None
            ):
                watchlist_rows_m = _list_watchlist_symbols_m(
                    db_path=final_db_path, limit=5000, include_params=True
                ) or []
                for watch_row_m in watchlist_rows_m:
                    _upsert_watchlist_symbol_m(
                        watch_row_m.get("symbol"),
                        params=watch_row_m.get("params") or {},
                        source=watch_row_m.get("source") or "artifact_preserve",
                        db_path=tmp_db_path,
                    )
        except Exception:
            pass
        try:
            os.makedirs(os.path.dirname(final_db_path), exist_ok=True)
        except Exception:
            pass
        try:
            if os.path.exists(final_db_path):
                try:
                    mt = os.path.getmtime(final_db_path)
                    if _time_mod.time() - mt < _A1_SYNC_TTL_SEC_M:
                        return True, datetime.now().strftime("%Y-%m-%d %H:%M"), valid_n, "existing_db_fresh"
                except Exception:
                    pass
        except Exception:
            pass
        try:
            if _replace_cache_database_preserving_watchlist_m is not None:
                _replace_cache_database_preserving_watchlist_m(tmp_db_path, final_db_path)
            else:
                os.replace(tmp_db_path, final_db_path)
        except Exception as replace_exc_m:
            if _replace_cache_database_preserving_watchlist_m is not None:
                return False, "", valid_n, f"atomic db replace error: {type(replace_exc_m).__name__}"
            try:
                shutil.copy2(tmp_db_path, final_db_path)
            except Exception as e2:
                return False, "", valid_n, f"db replace error: {type(e2).__name__}"
        ts_now = datetime.now().strftime("%Y-%m-%d %H:%M")
        try:
            if _set_stat_m is not None:
                _set_stat_m("a1_last_sync_ts", ts_now, db_path=final_db_path)
                _set_stat_m("a1_last_valid_n", valid_n, db_path=final_db_path)
        except Exception:
            pass
        return True, ts_now, valid_n, ""
    except Exception as e:
        return False, "", 0, f"unexpected: {type(e).__name__}"
    finally:
        try:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass


def _a1_sync_artifact_v5_m() -> bool:
    global _ARTIFACT_SYNC_OK_M, _ARTIFACT_LAST_SYNC_TS_M, _ARTIFACT_CACHED_N_M, _ARTIFACT_LAST_ERROR_M
    log = logging.getLogger(__name__)
    token = _a1_read_gh_token_m()
    if not token:
        _ARTIFACT_LAST_ERROR_M = "GH_PAT/GITHUB_TOKEN not set"
        _ARTIFACT_SYNC_OK_M = False
        return False
    if _get_stat_m is not None:
        try:
            dbp = _get_cache_db_path_m() if _get_cache_db_path_m is not None else None
            cached_ts = None
            if dbp and os.path.exists(dbp):
                try:
                    cached_ts = _get_stat_m("a1_last_sync_ts", None, db_path=dbp)
                except Exception:
                    cached_ts = None
            if cached_ts:
                try:
                    dt = datetime.strptime(str(cached_ts), "%Y-%m-%d %H:%M")
                    age = (datetime.now() - dt).total_seconds()
                    if age < _A1_SYNC_TTL_SEC_M:
                        try:
                            valid_n = _get_stat_m("a1_last_valid_n", 0, db_path=dbp) or 0
                        except Exception:
                            valid_n = 0
                        if valid_n >= _A1_MIN_VALID_CACHED_M:
                            _ARTIFACT_SYNC_OK_M = True
                            _ARTIFACT_LAST_SYNC_TS_M = str(cached_ts)
                            _ARTIFACT_CACHED_N_M = int(valid_n)
                            _ARTIFACT_LAST_ERROR_M = ""
                            return True
                except Exception:
                    pass
        except Exception:
            pass
    try:
        ok, ts, vn, err = _a1_fetch_latest_artifact_cached_m(token)
    except Exception as e:
        ok, ts, vn, err = False, "", 0, f"cached_call: {type(e).__name__}"
    _ARTIFACT_SYNC_OK_M = bool(ok)
    if ok:
        _ARTIFACT_LAST_SYNC_TS_M = ts or datetime.now().strftime("%Y-%m-%d %H:%M")
        _ARTIFACT_CACHED_N_M = int(vn)
        _ARTIFACT_LAST_ERROR_M = ""
    else:
        _ARTIFACT_LAST_SYNC_TS_M = ts or ""
        _ARTIFACT_CACHED_N_M = int(vn)
        _ARTIFACT_LAST_ERROR_M = err or "unknown error"
        log.warning("A1 artifact sync failed (mobile): %s", _ARTIFACT_LAST_ERROR_M)
    return bool(ok)


@st.cache_resource(ttl=_A1_SYNC_TTL_SEC_M, show_spinner=False)
def _a1_fetch_latest_artifact_cached_m(gh_token: str):
    return _a1_fetch_latest_artifact_impl_m(gh_token)


_FORCE_LIVE_FLAG_KEY_M = "_force_live_bang_ts_m"
_FORCE_LIVE_WINDOW_SEC_M = 5 * 60
_GHA_WORKFLOW_FILE_M = "data-fetcher-15min.yml"
_GHA_DEFAULT_BRANCH_M = "main"


def _is_force_live_requested_m() -> bool:
    try:
        ts = st.session_state.get(_FORCE_LIVE_FLAG_KEY_M)
        if not ts:
            return False
        try:
            age = float(_time_mod.time()) - float(ts)
        except Exception:
            return False
        return 0 <= age < _FORCE_LIVE_WINDOW_SEC_M
    except Exception:
        return False


def _trigger_github_datafetcher_workflow_m(extra_symbols_csv: str = "") -> Tuple[bool, str]:
    log = logging.getLogger(__name__)
    gh_token = _a1_read_gh_token_m()
    if not gh_token:
        return False, "未設定 GH_PAT/GITHUB_TOKEN，無法觸發 GitHub Action。"
    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "hk-stock-sma-force-refresh-m/1.0",
    }
    url = (
        f"https://api.github.com/repos/{_GH_OWNER_M}/{_GH_REPO_M}"
        f"/actions/workflows/{requests.utils.quote(_GHA_WORKFLOW_FILE_M)}/dispatches"
    )
    payload = {
        "ref": _GHA_DEFAULT_BRANCH_M,
        "inputs": {
            "extra_symbols": str(extra_symbols_csv or "").strip(),
            "log_level": "INFO",
        },
    }
    try:
        r = requests.post(url, headers=headers, json=payload, timeout=20, allow_redirects=True)
    except Exception as e:
        return False, f"網路錯誤：{type(e).__name__}"
    if r.status_code in (201, 202, 204):
        return True, "已觸發 GitHub Action 背景重新抓取數據。"
    msg = f"觸發失敗 HTTP {r.status_code}"
    try:
        j = r.json()
        if isinstance(j, dict):
            m = j.get("message") or ""
            if m:
                msg += f"：{str(m)[:120]}"
    except Exception:
        pass
    log.warning("GHA dispatch failed (mobile): %s", msg)
    return False, msg


def _perform_force_refresh_bang_m(extra_symbols_list: Optional[List[str]] = None, gv7_ref=None, ghws_ref=None, a1_cached_ref=None) -> Tuple[bool, str]:
    try:
        if ghws_ref is not None:
            try:
                ghws_ref.clear()
            except Exception:
                pass
        if gv7_ref is not None:
            try:
                gv7_ref.clear()
            except Exception:
                pass
        if a1_cached_ref is not None:
            try:
                a1_cached_ref.clear()
            except Exception:
                pass
    except Exception:
        pass
    try:
        st.session_state[_FORCE_LIVE_FLAG_KEY_M] = float(_time_mod.time())
    except Exception:
        pass
    syms_csv = ""
    if extra_symbols_list:
        cleaned = []
        seen = set()
        for s in extra_symbols_list:
            cs = clean_ticker_input(s)
            if not cs:
                continue
            if cs in seen:
                continue
            seen.add(cs)
            cleaned.append(cs)
        syms_csv = ",".join(cleaned)
    ok_gha, msg_gha = _trigger_github_datafetcher_workflow_m(syms_csv)
    live_note = "已清除本機所有數據快取，並要求當前頁面直接從 yfinance 重新抓取。"
    if ok_gha:
        return True, f"{live_note}\n{msg_gha}"
    return False, f"{live_note}\n⚠️ {msg_gha}"


try:
    from cache_layer import (
        ensure_schema as _ensure_cache_schema_m,
        get_all_stats as _get_all_cache_stats_m,
        get_cached_ohlcv as _get_cached_ohlcv_m,
        get_queue_depth as _get_queue_depth_m,
        request_async_fetch as _request_async_fetch_m,
        upsert_ohlcv as _upsert_ohlcv_m,
        get_cache_db_path as _get_cache_db_path_m,
        list_cached_symbols as _list_cached_symbols_m,
        get_stat as _get_stat_m,
        set_stat as _set_stat_m,
        upsert_watchlist_symbol as _upsert_watchlist_symbol_m,
        delete_watchlist_symbol as _delete_watchlist_symbol_m,
        list_watchlist_symbols as _list_watchlist_symbols_m,
        replace_cache_database_preserving_watchlist as _replace_cache_database_preserving_watchlist_m,
    )
    # ⛔ 舊 L370 移除全域同步 A1 artifact（會在 GitHub API 120s timeout 卡死）→ 改下面 _bootstrap_background_init_m() 背景 thread 非同步
    try:
        _ensure_cache_schema_m(None)
        _CACHE_LAYER_OK_M = True
    except Exception as _exc_cache_init_m:
        import logging as _logging_m
        _logging_m.getLogger(__name__).warning("SQLite cache init failed (mobile): %s", _exc_cache_init_m)
except Exception:
    _CACHE_LAYER_OK_M = False


# ===== 背景非同步初始化：A1 artifact sync + Firestore migration（不阻塞頁面渲染）=====
_A1_BOOTSTRAP_DONE_KEY_M = "_a1_bootstrap_done_m_v97"


def _run_firestore_migrate_in_bg_m() -> int:
    if (
        _list_watchlist_symbols_m is None
        or _upsert_watchlist_symbol_m is None
    ):
        return 0
    try:
        from watchlist_storage import get_db as _get_db_bg_m
        _db_mig_m = _get_db_bg_m()
        if _db_mig_m is None:
            return 0
        _wl_mig_m = get_watchlist_from_firestore(_db_mig_m) or {}
        _sqlite_syms_m = {r["symbol"] for r in _list_watchlist_symbols_m(limit=5000)}
        _mig_count_m = 0
        for _sym_m, _par_m in _wl_mig_m.items():
            if str(_sym_m).strip().upper() not in _sqlite_syms_m:
                try:
                    _upsert_watchlist_symbol_m(
                        _sym_m,
                        params=_par_m if isinstance(_par_m, dict) else None,
                        source="firestore_migrate_m",
                    )
                    _mig_count_m += 1
                except Exception:
                    pass
        if _mig_count_m:
            logging.getLogger(__name__).info("Mobile Firestore→SQLite watchlist migration: %d symbols copied.", _mig_count_m)
        return int(_mig_count_m)
    except Exception as _exc_mig_bg_m:
        logging.getLogger(__name__).info("Mobile Firestore→SQLite migration bg skipped: %s", _exc_mig_bg_m)
        return 0


def _bootstrap_background_init_m() -> None:
    """背景 thread 執行：A1 artifact 同步 + Firestore migration，不阻塞頁面首屏渲染（<1s 看到骨架）。"""
    try:
        # Step 1: 先做本地 mtime fastpath — 如果本地 DB < 9 分鐘，直接跳過 A1 sync，不打 GitHub API（避免 GH 限流卡死）
        _skip_a1 = False
        if _get_cache_db_path_m is not None and _get_stat_m is not None:
            try:
                dbp = _get_cache_db_path_m()
                if dbp and os.path.exists(dbp):
                    try:
                        cached_ts = _get_stat_m("a1_last_sync_ts", None, db_path=dbp)
                        if cached_ts:
                            try:
                                dt = datetime.strptime(str(cached_ts), "%Y-%m-%d %H:%M")
                                age = (datetime.now() - dt).total_seconds()
                                if age < _A1_SYNC_TTL_SEC_M:
                                    try:
                                        valid_n = int(_get_stat_m("a1_last_valid_n", 0, db_path=dbp) or 0)
                                    except Exception:
                                        valid_n = 0
                                    if valid_n >= _A1_MIN_VALID_CACHED_M:
                                        global _ARTIFACT_SYNC_OK_M, _ARTIFACT_LAST_SYNC_TS_M, _ARTIFACT_CACHED_N_M
                                        _ARTIFACT_SYNC_OK_M = True
                                        _ARTIFACT_LAST_SYNC_TS_M = str(cached_ts)
                                        _ARTIFACT_CACHED_N_M = valid_n
                                        _skip_a1 = True
                            except Exception:
                                pass
                    except Exception:
                        pass
            except Exception:
                pass
        if not _skip_a1:
            _a1_sync_artifact_v5_m()
    except Exception as _exc_a1_bg_m:
        logging.getLogger(__name__).warning("A1 artifact sync bg failed (mobile): %s", _exc_a1_bg_m)
    try:
        _run_firestore_migrate_in_bg_m()
    except Exception:
        pass


# 只在當前 session 第一次 rerun 才啟動背景 thread（避免點按鈕 rerun 重複啟動）
if _A1_BOOTSTRAP_DONE_KEY_M not in st.session_state:
    try:
        import threading as _th_m
        st.session_state[_A1_BOOTSTRAP_DONE_KEY_M] = True
        _th_m.Thread(target=_bootstrap_background_init_m, daemon=True).start()
    except Exception as _e_th_start:
        # ☢️ 卡死修復 3：Thread 啟動失敗時 → 不再 fallback 同步呼叫（之前寫法會把同步做 A1 GH API 120s timeout → 直接黑頁卡到 timeout），改成直接跳過，下次 rerun 再重試
        import logging as _lg_bg_fail
        _lg_bg_fail.getLogger(__name__).warning(
            "Mobile background thread launch failed, SKIP sync fallback (avoid blocking): %s", _e_th_start
        )
        try:
            _ARTIFACT_LAST_ERROR_M = f"bg_thread_launch: {type(_e_th_start).__name__}"
        except Exception:
            pass

# yfinance crumb 穩定化：指定 TZ cache 到可寫 temp 目錄 + 升級 session UA
try:
    _yf_tz_dir_m = Path(gettempdir()) / "hk_stock_sma_yf_tzcache_m"
    _yf_tz_dir_m.mkdir(parents=True, exist_ok=True)
    try:
        yf.set_tz_cache_location(str(_yf_tz_dir_m))
    except Exception:
        pass
except Exception:
    pass
_YF_UAS_M = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1",
]

# yfinance session 共享管理器 + 錯誤黑名單 (連續失敗 2 次後 M 秒內不重試)
class _YFSessionManager_M:
    def __init__(self):
        self._sessions = []
        self._last_refresh = 0.0
        self._error_count: Dict[str, int] = {}
        self._error_until: Dict[str, float] = {}
        self._lock = None
        try:
            import threading as _th_m
            self._lock = _th_m.RLock()
        except Exception:
            self._lock = None

    def _acquire(self):
        if self._lock is not None:
            self._lock.acquire()

    def _release(self):
        if self._lock is not None:
            self._lock.release()

    def _maybe_refresh_sessions(self):
        # ☢️ 卡死修復 2：_YFSessionManager_M 全域初始化時 _maybe_refresh_sessions 第一次會真的建 3 個 requests.Session，
        # 冷啟 Python 時 DNS lookup/conn pool 初始化可能 1~2s → 模組 import 卡死；改成 lazy，只有第一次真的 get_session() 才建。
        now = _time_mod.time()
        if self._sessions and (now - self._last_refresh) < 600:
            return
        new_sessions = []
        try:
            for ua in _YF_UAS_M:
                try:
                    sess = requests.Session()
                    sess.headers["User-Agent"] = ua
                    sess.headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
                    sess.headers["Accept-Language"] = "en-US,en;q=0.9,zh-HK;q=0.8,zh;q=0.7"
                    new_sessions.append(sess)
                except Exception:
                    continue
            if new_sessions:
                self._sessions = new_sessions
                self._last_refresh = now
                yf_sess_getter = getattr(yf, "_get_session", None)
                if callable(yf_sess_getter):
                    try:
                        cur = yf_sess_getter()
                        if cur is not None and new_sessions:
                            cur.headers.update(new_sessions[0].headers)
                    except Exception:
                        pass
        except Exception:
            pass

    def should_skip(self, ticker):
        self._acquire()
        try:
            until = self._error_until.get(ticker, 0.0)
            if until and _time_mod.time() < until:
                return True
            return False
        finally:
            self._release()

    def get_session(self):
        self._acquire()
        try:
            self._maybe_refresh_sessions()
            if self._sessions:
                return self._sessions[_rand_mod.randint(0, len(self._sessions) - 1)]
            return None
        finally:
            self._release()

    def record_success(self, ticker):
        self._acquire()
        try:
            self._error_count[ticker] = 0
            self._error_until.pop(ticker, None)
        finally:
            self._release()

    def record_failure(self, ticker, cooldown_sec=180):
        self._acquire()
        try:
            c = (self._error_count.get(ticker, 0) or 0) + 1
            self._error_count[ticker] = c
            if c >= 2:
                self._error_until[ticker] = _time_mod.time() + cooldown_sec
        finally:
            self._release()

_YF_SESS_MGR_M = _YFSessionManager_M()

_APP_BUILD_M = {
    "commit": "265bcda+factor27+devpc_iidpc+hangfix6+ignore",
    "time": "2026-09-24 12:40",
    "tag": "PMAX Factor 20→27 (0.704→0.148); Home 7→9 cols (DEVpc/IIDpc); Sort 6 metrics+遞減↓遞增↑; Mobile 6-layer cold boot guard; .gitignore; Tencent/Eastmoney P0/P0.5 fallback added to mobile get_data_v7",
}
try:
    _APP_BUILD_M["yf_version"] = getattr(yf, "__version__", "n/a")
except Exception:
    _APP_BUILD_M["yf_version"] = "n/a"

# yfinance 版本緊急守門員：1.x 直接 fallback 原生 requests
try:
    _yfv_parts_m = [int(p) for p in (getattr(yf, "__version__", "0.0.0") or "0.0.0").split(".") if p.isdigit()]
    _YF_VER_MAJOR_M = _yfv_parts_m[0] if _yfv_parts_m else 0
except Exception:
    _YF_VER_MAJOR_M = 0
_YF_IS_BROKEN_V1_M = _YF_VER_MAJOR_M >= 1

# ☢️ 卡死修復 4：全局 CSS st.markdown 移出頂層 → 放到 Session state 初始化後 main UI 內
# （原因：頂層 import 階段呼叫 st.markdown 會讓 Streamlit 認為「使用者已開始輸出」，一旦 st.set_page_config 任何失敗或順序異常，
#  就會進入 SetupPageAlreadyCalled/HeadAlreadyWritten 死狀態 → 全黑頁，只有 Stop 恆亮）
# 舊 L627 全域樣式：改放到 L1430 main_if 區塊 _inject_global_css_once_m() 內，由 session_state flag 保護只注入一次
_WL_INLINE_ROW_CSS_INJECTED_KEY_M = "_wl_inline_row_css_done_v97"
_BIG_FONT_CSS_INJECTED_KEY_M = "_big_font_css_done_v97"

def _inject_global_css_once_m():
    """只在真正要渲染 UI 時才注入全局 CSS（session_state flag 避免每次 rerun 重複注入 ~1.2KB）。卡死修復 4"""
    if st.session_state.get(_BIG_FONT_CSS_INJECTED_KEY_M):
        return
    st.markdown("""
<style>
    /* 全局表格樣式 */
    .big-font-table { 
        font-size: 14px !important; 
        width: 100%; 
        border-collapse: collapse; 
        text-align: center; 
        font-family: 'Arial', sans-serif;
        margin-bottom: 20px;
    }
    .big-font-table th { 
        background-color: #f8f9fa; 
        color: #212529; 
        padding: 10px; 
        border: 1px solid #dee2e6; 
        font-weight: bold; 
    }
    .big-font-table td { 
        padding: 8px; 
        border: 1px solid #dee2e6; 
        color: #31333F; 
    }
    .big-font-table td:first-child {
        font-weight: bold;
        text-align: left;
        background-color: #fff;
        width: 140px;
    }
    .pos-val { color: #d9534f; font-weight: bold; }
    .neg-val { color: #28a745; font-weight: bold; }
    
    .header-row td {
        background-color: #ffffff !important; 
        font-weight: bold;
        color: #000;
        border-bottom: 2px solid #dee2e6;
    }
    .data-row td {
        background-color: #d4edda !important;
        color: #000;
        font-weight: normal;
    }
    .section-title {
        background-color: #FFFF00 !important;
        color: #000;
        font-weight: bold;
        text-align: left;
        padding: 10px;
        font-size: 16px;
        border: 1px solid #dee2e6;
    }
    
    .stButton>button { width: 100%; height: 3em; font-size: 18px; }
    .watchlist-inline-row>div {
        display: flex !important;
        flex-direction: row !important;
        flex-wrap: nowrap !important;
        align-items: stretch !important;
        gap: 6px !important;
    }
    .watchlist-inline-row [data-testid="column"] {
        width: auto !important;
        flex: 1 1 auto !important;
        min-width: 0 !important;
    }
    .watchlist-inline-row [data-testid="column"]+[data-testid="column"] {
        flex: 0 0 auto !important;
        width: auto !important;
    }
    
    /* 手机端优化 */
    @media (max-width: 768px) {
        .big-font-table {
            font-size: 12px !important;
        }
        .big-font-table td {
            padding: 6px !important;
        }
    }
</style>
""", unsafe_allow_html=True)
    try:
        st.session_state[_BIG_FONT_CSS_INJECTED_KEY_M] = True
    except Exception:
        pass

# --- 數據庫連接 (Firebase) ---
def get_secrets_dict() -> Dict[str, Any]:
    try:
        return dict(st.secrets)
    except Exception:
        return {}

_FIREBASE_DB_CACHE_M: Dict[str, Any] = {}
_FIREBASE_DB_CACHE_TS_M: float = 0.0
_FIREBASE_DB_CACHE_TTL_M: float = 900.0

@st.cache_resource(ttl=900, show_spinner=False)
def get_db():
    import time as _fb_t_m
    global _FIREBASE_DB_CACHE_M, _FIREBASE_DB_CACHE_TS_M
    cache_key = "_fb_db_singleton_v1_m"
    now = _fb_t_m.time()
    if (now - _FIREBASE_DB_CACHE_TS_M) < _FIREBASE_DB_CACHE_TTL_M and _FIREBASE_DB_CACHE_M.get(cache_key) is not None:
        return _FIREBASE_DB_CACHE_M[cache_key]
    db_out = None
    deadline = now + 12.0
    try:
        if not firebase_admin._apps:
            secrets = get_secrets_dict()
            if "firebase" in secrets:
                firebase_cfg = secrets.get("firebase", {})
                if "json_content" in firebase_cfg:
                    try:
                        if _fb_t_m.time() >= deadline:
                            return None
                        key_dict = json.loads(firebase_cfg["json_content"])
                        cred = credentials.Certificate(key_dict)
                        firebase_admin.initialize_app(cred)
                    except json.JSONDecodeError:
                        return None
                elif "private_key" in firebase_cfg:
                    try:
                        if _fb_t_m.time() >= deadline:
                            return None
                        key_dict = dict(firebase_cfg)
                        if "\\n" in key_dict["private_key"]:
                            key_dict["private_key"] = key_dict["private_key"].replace("\\n", "\n")
                        cred = credentials.Certificate(key_dict)
                        firebase_admin.initialize_app(cred)
                    except Exception:
                        return None
                else:
                    return None
            elif os.path.exists("service_account.json"):
                if _fb_t_m.time() >= deadline:
                    return None
                cred = credentials.Certificate("service_account.json")
                firebase_admin.initialize_app(cred)
            else:
                return None
        if _fb_t_m.time() >= deadline:
            return None
        db_out = firestore.client()
    except Exception:
        db_out = None
    if db_out is not None:
        _FIREBASE_DB_CACHE_M[cache_key] = db_out
        _FIREBASE_DB_CACHE_TS_M = _fb_t_m.time()
    return db_out


def get_watchlist_local_sqlite_fallback_m() -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    try:
        if _CACHE_LAYER_OK_M and _list_watchlist_symbols_m is not None:
            rows = _list_watchlist_symbols_m(limit=5000, include_params=True) or []
            for r in rows:
                sym_raw = str(r.get("symbol") or "").strip().upper()
                if not sym_raw:
                    continue
                sym = get_yahoo_ticker(sym_raw)
                params = dict(r.get("params") or {}) if isinstance(r.get("params"), dict) else {}
                if sym in out:
                    try:
                        _m = dict(out[sym])
                        _m.update(params)
                        out[sym] = _m
                    except Exception:
                        out[sym] = params
                else:
                    out[sym] = params
    except Exception:
        pass
    return out


def get_watchlist_from_db():
    try:
        now = time.time()
        cache_key = "_wl_cache_v2"
        cache_ts_key = "_wl_cache_ts_v2"
        cache_val = st.session_state.get(cache_key, None)
        cache_ts = st.session_state.get(cache_ts_key, 0.0)
        deleted_ids = set(st.session_state.get("_wl_deleted_ids_v1", set()) or set())
        if cache_val and isinstance(cache_val, dict) and (now - cache_ts) < 60.0:
            return {k: v for k, v in cache_val.items() if normalize_hk_code(k) not in deleted_ids}
        wl = get_watchlist_local_sqlite_fallback_m()
        db = None
        try:
            _fb_future_m = [None]
            import threading as _th_fb_m
            def _fb_fetch_bg_m():
                try:
                    _fb_future_m[0] = get_watchlist_from_firestore(db) if db is not None else None
                except Exception:
                    try:
                        if db is not None:
                            doc_ref = db.collection('stock_app').document('watchlist')
                            doc = doc_ref.get(timeout=8)
                            if doc.exists:
                                _fb_future_m[0] = doc.to_dict() or {}
                    except Exception:
                        _fb_future_m[0] = None
            db = get_db()
            if db is not None:
                t = _th_fb_m.Thread(target=_fb_fetch_bg_m, daemon=True)
                t.start()
                t.join(timeout=10.0)
            fb_wl = _fb_future_m[0] if isinstance(_fb_future_m[0], dict) else None
            if fb_wl:
                for k, v in fb_wl.items():
                    kk_raw = str(k).strip().upper()
                    if not kk_raw:
                        continue
                    kk = get_yahoo_ticker(kk_raw)
                    v_dict = dict(v) if isinstance(v, dict) else {}
                    if kk in wl:
                        try:
                            _m = dict(wl[kk])
                            _m.update(v_dict)
                            wl[kk] = _m
                        except Exception:
                            wl[kk] = v_dict
                    else:
                        wl[kk] = v_dict
                if _CACHE_LAYER_OK_M and _upsert_watchlist_symbol_m is not None:
                    for k, v in fb_wl.items():
                        kk_raw = str(k).strip().upper()
                        if not kk_raw:
                            continue
                        kk = get_yahoo_ticker(kk_raw)
                        try:
                            _upsert_watchlist_symbol_m(kk, params=dict(v) if isinstance(v, dict) else None, source="firestore_sync_bg")
                        except Exception:
                            pass
        except Exception:
            pass
        if deleted_ids:
            wl = {k: v for k, v in wl.items() if normalize_hk_code(k) not in deleted_ids}
        if wl:
            try:
                st.session_state[cache_key] = dict(wl)
                st.session_state[cache_ts_key] = now
            except Exception:
                pass
        elif cache_val and isinstance(cache_val, dict):
            return {k: v for k, v in cache_val.items() if normalize_hk_code(k) not in deleted_ids}
        return dict(wl) if isinstance(wl, dict) else {}
    except Exception:
        return get_watchlist_local_sqlite_fallback_m()


def update_stock_in_db(symbol, params=None):
    db = get_db()
    if not db:
        st.error("無法連接數據庫：Firebase 未初始化，請檢查 secrets 或 service_account.json")
        return False
    try:
        saved_symbol = save_watchlist_symbol(db, symbol, params)
        try:
            deleted_ids = set(st.session_state.get("_wl_deleted_ids_v1", set()) or set())
            deleted_ids.discard(normalize_hk_code(saved_symbol))
            st.session_state["_wl_deleted_ids_v1"] = deleted_ids
        except Exception:
            pass
        st.toast(f"已同步 {saved_symbol}", icon="☁️")
        try:
            st.session_state.pop("_wl_cache_v2", None)
            st.session_state.pop("_wl_cache_ts_v2", None)
        except Exception:
            pass
        if _CACHE_LAYER_OK_M and _upsert_watchlist_symbol_m is not None:
            try:
                _upsert_watchlist_symbol_m(saved_symbol, params=params, source="firestore_sync_m")
            except Exception:
                pass
        return True
    except Exception as e:
        err_msg = f"{type(e).__name__}: {str(e)}"
        if len(err_msg) > 300:
            err_msg = err_msg[:300] + "..."
        st.error(f"收藏失敗：{symbol} 無法寫入資料庫。\n錯誤：{err_msg}")
        return False


def remove_stock_from_db(symbol):
    db = get_db()
    if not db:
        st.error("無法連接數據庫：Firebase 未初始化，請檢查 secrets 或 service_account.json")
        return False
    try:
        removed_symbol = delete_watchlist_symbol(db, symbol)
        deleted_id = normalize_hk_code(removed_symbol or symbol)
        try:
            deleted_ids = set(st.session_state.get("_wl_deleted_ids_v1", set()) or set())
            deleted_ids.add(deleted_id)
            st.session_state["_wl_deleted_ids_v1"] = deleted_ids
        except Exception:
            pass
        try:
            cached_watchlist = st.session_state.get("_wl_cache_v2", {}) or {}
            st.session_state["_wl_cache_v2"] = remove_hk_symbol_from_mapping(
                cached_watchlist,
                removed_symbol or symbol,
            )
            st.session_state["_wl_cache_ts_v2"] = float(time.time())
        except Exception:
            pass
        if _CACHE_LAYER_OK_M and _delete_watchlist_symbol_m is not None:
            for alias in hk_ticker_storage_aliases(removed_symbol or symbol):
                try:
                    _delete_watchlist_symbol_m(alias)
                except Exception:
                    pass
        st.toast(f"已移除 {removed_symbol}", icon="🗑️")
        return True
    except Exception as e:
        err_msg = f"{type(e).__name__}: {str(e)}"
        if len(err_msg) > 300:
            err_msg = err_msg[:300] + "..."
        st.error(f"移除失敗：{symbol} 無法從資料庫刪除。\n錯誤：{err_msg}")
        return False

# --- 輔助功能 ---
def clean_ticker_input(symbol):
    return str(symbol).strip().replace(" ", "").replace(".HK", "").replace(".hk", "")

def get_yahoo_ticker(symbol):
    normalized = to_yahoo_hk_ticker(symbol)
    return normalized or symbol


@st.cache_resource(show_spinner=False)
def get_share_base_provider():
    """Return the shared total-issued-share provider chain."""
    return build_default_share_base_provider()


def get_turnover_share_base(ticker_obj):
    return get_share_base_provider().get_share_base(ticker_obj).share_base


def _resolve_share_base_post_m(df: pd.DataFrame, symbol: str):
    approx_note = None
    share_base = None
    try:
        t_obj = yf.Ticker(get_yahoo_ticker(symbol))
        share_base = get_turnover_share_base(t_obj)
    except Exception:
        share_base = None

    if share_base is not None and pd.notna(share_base) and float(share_base) > 0:
        return float(share_base), approx_note

    return None, "NO_VERIFIED_TOTAL_ISSUED_SHARES"

def send_telegram_msg(token, chat_id, message):
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": chat_id, "text": message, "parse_mode": "HTML"}
    try:
        resp = requests.post(url, json=payload)
        if not resp.ok: return False, f"Error {resp.status_code}: {resp.text}"
        return True, "OK"
    except Exception as e: return False, str(e)

def calculate_willr(high, low, close, period):
    highest_high = high.rolling(window=period).max()
    lowest_low = low.rolling(window=period).min()
    denom = (highest_high - lowest_low).where((highest_high - lowest_low) != 0)
    wr = -100 * ((highest_high - close) / denom)
    return wr

def simulate_bs_data(df, tsi):
    if tsi is None or tsi == 0:
        return df
    vol = df['Volume'].fillna(0)
    df['UBTB'] = vol * 0.15 
    df['BTB']  = vol * 0.25 
    df['RIB']  = vol * 0.10 
    df['UBTS'] = vol * 0.15 
    df['BTS']  = vol * 0.25 
    df['RIS']  = vol * 0.10 
    denom = float(tsi)
    df['MMB'] = (df['UBTB'] * 0.9 + df['BTB'] * 0.7) / denom * 100
    df['RTB'] = (df['UBTB'] * 0.1 + df['BTB'] * 0.3 + df['RIB']) / denom * 100
    df['MMS'] = (df['UBTS'] * 0.1 + df['BTS'] * 0.7) / denom * 100
    df['RTS'] = (df['UBTS'] * 0.1 + df['BTS'] * 0.3 + df['RIS']) / denom * 100
    return df


def calc_pmax_dev_matrix_m(df: pd.DataFrame,
                           pmax_window: int = 212,
                           s_divisor: int = 24,
                           s_min_num: int = 3,
                           s_max_num: int = 9,
                           avg_window: int = 3,
                           num_rows: int = 3):
    result = {
        "ok": False,
        "reason": "",
        "pm": None,
        "pm_window": pmax_window,
        "s_cols": [],
        "s_values": {},
        "rows": [],
    }
    if df is None or df.empty:
        result["reason"] = "df is empty"
        return result
    try:
        work = df.copy()
        if "Close" not in work.columns:
            result["reason"] = "missing Close column"
            return result
        work["_close"] = pd.to_numeric(work["Close"], errors="coerce")
        if "High" in work.columns:
            work["_hi"] = pd.to_numeric(work["High"], errors="coerce")
            hi_series = work["_hi"]
        else:
            hi_series = work["_close"]
        top = min(len(work), pmax_window)
        if top < 30:
            result["reason"] = f"僅 {len(work)} 列，不足 Pmax({pmax_window})"
            return result
        recent = work.tail(top)
        combined = pd.concat([recent["_close"].replace(0, np.nan),
                              hi_series.tail(top).replace(0, np.nan)], axis=1)
        combined_max = combined.max(axis=1, skipna=True).dropna()
        if combined_max.empty:
            result["reason"] = "無法取得最高價"
            return result
        Pm = float(combined_max.max())
        if not np.isfinite(Pm) or Pm <= 0:
            result["reason"] = f"Pm={Pm} 非合理正數"
            return result
        result["pm"] = Pm
        s_cols = []
        s_vals = {}
        for idx, k in enumerate(range(s_min_num, s_max_num + 1)):
            name = f"S{idx + 1}"
            s_cols.append(name)
            s_vals[name] = float(Pm * k / s_divisor)
        result["s_cols"] = s_cols
        result["s_values"] = s_vals
        S_ordered = [s_vals[n] for n in s_cols]
        N_S = len(s_cols)
        if len(work) < avg_window:
            result["reason"] = f"列數 {len(work)} 小於 Avg 視窗 {avg_window}"
            return result
        work["_avg3"] = work["_close"].rolling(window=avg_window, min_periods=avg_window).mean()
        tri_map = {}
        dev_dicts = []
        sn_idx_list = []
        avg3_list = []
        dates = pd.to_datetime(work.index)
        for t in range(len(work)):
            avg3 = work["_avg3"].iloc[t]
            avg3_list.append(avg3)
            if pd.isna(avg3):
                sn_idx_list.append(None)
                dev_dicts.append({})
                continue
            best_idx = 0
            best_abs = float("inf")
            for i in range(N_S):
                d = abs(float(avg3) - S_ordered[i])
                if d < best_abs:
                    best_abs = d
                    best_idx = i
            sn_idx_list.append(best_idx)
            if best_idx == 0:
                tri = [0, 1, 2]
            elif best_idx == N_S - 1:
                tri = [N_S - 3, N_S - 2, N_S - 1]
            else:
                tri = [best_idx - 1, best_idx, best_idx + 1]
            tri_map[t] = tri
            d_dict = {}
            for j in tri:
                Sj = S_ordered[j]
                if Sj <= 0 or not np.isfinite(Sj):
                    d_dict[s_cols[j]] = float("nan")
                else:
                    d_dict[s_cols[j]] = (float(avg3) - Sj) / Sj * 100.0
            dev_dicts.append(d_dict)
        total = len(work)
        pick_start = max(0, total - num_rows)
        rows_out = []
        for t in range(pick_start, total):
            date_str = dates[t].strftime("%Y-%m-%d") if pd.notna(dates[t]) else ""
            avg3 = avg3_list[t]
            sn_idx = sn_idx_list[t]
            tri = tri_map.get(t)
            rows_out.append({
                "date": date_str,
                "avg3": float(avg3) if (avg3 is not None and pd.notna(avg3)) else None,
                "sn_idx": sn_idx,
                "tri_idx": list(tri) if tri is not None else None,
                "dev": dev_dicts[t],
            })
        result["rows"] = rows_out
        result["ok"] = True
        return result
    except Exception as exc:
        result["ok"] = False
        result["reason"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return result


def render_pmax_dev_table_m(matrix, prefix: str = "md2_"):
    if matrix is None:
        st.info("無 Pmax Dev 矩陣數據。")
        return
    if not matrix.get("ok"):
        st.info(f"Pmax Dev 矩陣未產生：{matrix.get('reason') or ''}")
        return
    s_cols = list(matrix.get("s_cols") or [])
    s_vals = matrix.get("s_values") or {}
    rows = list(matrix.get("rows") or [])
    Pm = matrix.get("pm")
    if not s_cols or not rows or Pm is None:
        st.info("Pmax Dev 矩陣：缺少必要欄位。")
        return
    css = f"""
    <style>
    .{prefix}wrap {{ margin: 4px 0 8px 0; }}
    table.{prefix}tbl {{
        width: 100%;
        border-collapse: collapse;
        font-family: Arial, sans-serif;
        font-size: 12px;
        color: #0f172a;
    }}
    table.{prefix}tbl th, table.{prefix}tbl td {{
        border: 1px solid #6cbf4b;
        padding: 6px 4px;
        text-align: center;
        vertical-align: middle;
        background: #a3d977;
    }}
    table.{prefix}tbl th {{
        background: #7fbf5a;
        font-weight: 700;
        text-align: left;
        white-space: nowrap;
    }}
    table.{prefix}tbl td.date-cell {{
        background: #7fbf5a;
        font-weight: 700;
        text-align: left;
        white-space: nowrap;
    }}
    table.{prefix}tbl td.tri {{ background: #b8e290; }}
    table.{prefix}tbl td.empty {{
        background: #ffffff;
        color: #94a3b8;
        border-color: #cbd5e1;
    }}
    .{prefix}note {{ font-size: 10px; color: #475569; margin: 2px 0 4px 0; }}
    </style>
    """
    st.markdown(css, unsafe_allow_html=True)
    s_show = "、".join([f"{n}={float(s_vals.get(n, 0)):.2f}" for n in s_cols])
    parts = []
    parts.append(f'<div class="{prefix}wrap">')
    parts.append(f'<div class="{prefix}note">Pm=Pmax({matrix.get("pm_window") or 212})={float(Pm):.2f}；候選 {s_show}；三元組=前1/Sn/後1。</div>')
    parts.append(f'<table class="{prefix}tbl">')
    parts.append("<thead><tr>")
    parts.append('<th rowspan="2">Date / Avg3</th>')
    for n in s_cols:
        sv = s_vals.get(n, 0)
        parts.append(f"<th>{n}={float(sv):.2f}</th>")
    parts.append("</tr></thead><tbody>")
    for r in rows:
        tri = r.get("tri_idx") or []
        dev_dict = r.get("dev") or {}
        date_str = str(r.get("date") or "")
        avg3 = r.get("avg3")
        avg3_s = f"{float(avg3):.2f}" if (avg3 is not None and pd.notna(avg3)) else "N/A"
        parts.append("<tr>")
        parts.append(f'<td class="date-cell">{date_str}<br><span style="font-size:10px;font-weight:500">Avg3={avg3_s}</span></td>')
        labels = ["Dev S(n−1)", "Dev Sn", "Dev S(n+1)"] if tri else []
        for j in range(len(s_cols)):
            if j in tri and tri and labels:
                pos = tri.index(j)
                label = labels[pos] if pos < len(labels) else ""
                parts.append(f'<td class="tri" style="font-weight:700">{label}</td>')
            else:
                parts.append('<td class="empty"></td>')
        parts.append("</tr><tr>")
        parts.append(f'<td class="date-cell">Dev(%)</td>')
        for j, name in enumerate(s_cols):
            if tri and j in tri and name in dev_dict:
                v = dev_dict.get(name)
                if v is None or (isinstance(v, float) and not np.isfinite(v)) or pd.isna(v):
                    parts.append('<td class="tri">-</td>')
                else:
                    color = "#166534" if float(v) >= 0 else "#991b1b"
                    parts.append(f'<td class="tri" style="color:{color};font-weight:700">{float(v):+.2f}%</td>')
            else:
                parts.append('<td class="empty">—</td>')
        parts.append("</tr>")
    parts.append("</tbody></table></div>")
    st.markdown("".join(parts), unsafe_allow_html=True)


PMAX_26_FIXED_INDICES_M: list = [
    0.704, 0.667, 0.630, 0.593, 0.556, 0.519, 0.500, 0.481, 0.463, 0.444,
    0.426, 0.407, 0.389, 0.370, 0.352, 0.333, 0.317, 0.302, 0.286, 0.270,
    0.238, 0.198, 0.185, 0.173, 0.160, 0.148,
]
PMAX_20_FIXED_INDICES_M: list = PMAX_26_FIXED_INDICES_M[:20]
PMAX_23_FIXED_INDICES_M: list = PMAX_26_FIXED_INDICES_M[:23]
PMAX_27_FIXED_INDICES_M: list = list(PMAX_26_FIXED_INDICES_M)

BUY_POINT_34_FACTORS_M: list = list(UPTREND_FACTORS)
BUY_POINT_20_FACTORS_M: list = BUY_POINT_34_FACTORS_M[:20]
BUY_POINT_23_FACTORS_M: list = BUY_POINT_34_FACTORS_M[:23]

CAL_TARGET_RED_VALUE_M: float = 3.5197

_F2_CSS_TABLE_INJECTED_KEY_M = "__f2_23x6_table_css_injected_m_20260907__"
_F2_GLOBAL_CSS_M = """
<style>
.f2m_wrap { width: 100%; margin: 4px 0 8px 0; }
.f2m_title { font-weight: 700; margin: 2px 0 4px 0; font-size: 13px; }
.f2m_note { color: #666; font-size: 11px; margin: 2px 0 4px 0; }
.f2m_tbl { border-collapse: collapse; width: 100%; table-layout: fixed; font-size: 11px; line-height: 1.15; }
.f2m_tbl th, .f2m_tbl td {
    border: 1px solid #cdd6d5; padding: 3px 4px; text-align: right; vertical-align: middle;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    height: 22px; line-height: 15px;
}
.f2m_tbl th { background: #eff4fb; text-align: center; font-weight: 700; height: 24px; }
.f2m_tbl .idx-cell { text-align: center; background: #f5f6f7; width: 32px; }
.f2m_tbl .factor-cell { text-align: right; background: #f2f5f4; width: 48px; }
.f2m_tbl .pmf-cell { text-align: right; background: #fff6df; font-weight: 700; width: 60px; }
.f2m_tbl .dev-cell, .f2m_tbl th.dev-col { text-align: right; background: #eef6ff; font-weight: 700; width: 60px; }
.f2m_tbl .date-cell, .f2m_tbl th.date-col { text-align: center; width: 96px; }
.f2m_tbl .cp-cell, .f2m_tbl th.cp-col { width: 64px; }
.f2m_tbl .tur-cell, .f2m_tbl th.tur-col { width: 60px; }
.f2m_tbl .amp-cell, .f2m_tbl th.amp-col { width: 60px; }
.f2m_tbl .row-alt td { background: #fbfcfb; }
</style>
"""

_PMAX_INDEX6_CSS_MOBILE_FLAG = "__p6m_css_mobile_injected_20260829__"
_PMAX_INDEX6_CSS_MOBILE = """
<style>
table.p6m_tbl {
    width: 100%;
    border-collapse: collapse;
    table-layout: fixed;
    font-family: Arial, Helvetica, sans-serif;
    font-size: 11px;
    line-height: 1.15;
    color: #0f172a;
}
table.p6m_tbl th, table.p6m_tbl td {
    border: 1px solid #6cbf4b;
    padding: 3px 4px;
    height: 22px;
    line-height: 15px;
    text-align: right;
    background: #a3d977;
    vertical-align: middle;
    overflow: hidden;
    text-overflow: ellipsis;
}
table.p6m_tbl th {
    background: #7fbf5a;
    font-weight: 700;
    text-align: left;
    height: 24px;
    white-space: nowrap;
}
table.p6m_tbl th.p6m-date-col,
table.p6m_tbl td.date-cell {
    width: 104px;
    background: #7fbf5a;
    font-weight: 700;
    text-align: center;
    white-space: nowrap;
}
table.p6m_tbl th.p6m-close-col, table.p6m_tbl td:nth-child(2) { width: 64px; }
table.p6m_tbl th.p6m-tur-col,   table.p6m_tbl td:nth-child(3) { width: 66px; }
table.p6m_tbl th.p6m-amp-col,   table.p6m_tbl td:nth-child(4) { width: 60px; }
table.p6m_tbl th.p6m-avg-col,   table.p6m_tbl td:nth-child(5) { width: 68px; }
table.p6m_tbl th.p6m-dev-col,   table.p6m_tbl td:nth-child(n+6) { width: 62px; }
table.p6m_tbl td.base-cell {
    background: #7fbf5a;
    font-weight: 700;
    text-align: left;
    white-space: nowrap;
}
table.p6m_tbl td.empty {
    background: #ffffff;
    color: #94a3b8;
    border-color: #cbd5e1;
    text-align: center;
}
table.p6m_tbl td.dev-pos { color: #166534; font-weight: 700; }
table.p6m_tbl td.dev-neg { color: #991b1b; font-weight: 700; }
table.p6m_tbl td.cal-red-box {
    border: 2.5px solid #dc2626 !important;
    box-shadow: inset 0 0 0 1px #fca5a5;
    background: #fee2e2;
}
.p6m_note { font-size: 10px; color: #475569; margin: 2px 0 4px 0; }
.p6m_title { font-size: 12px; font-weight: 800; margin: 0 0 3px 0; color: #0f172a; }
</style>
"""


def _ensure_global_css_pmax_index6_mobile():
    if not st.session_state.get(_PMAX_INDEX6_CSS_MOBILE_FLAG, False):
        st.markdown(_PMAX_INDEX6_CSS_MOBILE, unsafe_allow_html=True)
        st.session_state[_PMAX_INDEX6_CSS_MOBILE_FLAG] = True


def calc_pmax_index6_matrix_m(df: pd.DataFrame,
                              pmax_window: int = 212,
                              avg_window: int = 3,
                              dev_offsets: list = None,
                              recent_rows: int = 26):
    """2026-08-29 性能優化：Pandas/numpy 向量化計算，與桌面 calc 邏輯一致。
    M1 向歷史 t−k / M2 20 Index 硬編碼（桌面與手機相同常量）。"""
    dev_offsets = dev_offsets if dev_offsets is not None else [0, 1, 2, 3, 4, 5]
    res = {
        "ok": False,
        "reason": "",
        "pm": None,
        "pm_window": pmax_window,
        "pm_date": None,
        "pm_reverse_index": None,
        "index_rows": [],
        "time_rows": [],
        "dev_offsets": list(dev_offsets),
        "cal_match": {"date": None, "k": None, "value": None, "abs_err": None},
        "index_rows_23": [],
        "index_rows_26": [],
        "cp_rows": [],
    }
    if df is None or df.empty:
        res["reason"] = "df empty"
        return res
    try:
        # Step 0: 強制 df index = DatetimeIndex + ASC（舊→新），避免 df 亂序或 DESC 時 tail(recent_rows) 抓錯 → 個股今天沒顯示
        df = df.copy()
        try:
            df.index = pd.to_datetime(df.index, errors="coerce")
            df = df.sort_index(ascending=True)
            df = df[df.index.notna()]
        except Exception:
            pass
        if "Close" not in df.columns:
            res["reason"] = "missing Close column"
            return res
        close_s = pd.to_numeric(df["Close"], errors="coerce")
        if "High" in df.columns:
            hi_s = pd.to_numeric(df["High"], errors="coerce")
        else:
            hi_s = close_s.copy()
        if "Turnover_Rate" in df.columns:
            tur_s = pd.to_numeric(df["Turnover_Rate"], errors="coerce")
        else:
            tur_s = pd.Series(np.nan, index=df.index)
        if "AMP" in df.columns:
            amp_s = pd.to_numeric(df["AMP"], errors="coerce")
        elif "High" in df.columns and "Low" in df.columns and "Close" in df.columns:
            prev_close = close_s.shift(1).replace(0, np.nan)
            hi = pd.to_numeric(df["High"], errors="coerce")
            lo = pd.to_numeric(df["Low"], errors="coerce")
            amp_s = (hi - lo) / prev_close * 100.0
        else:
            amp_s = pd.Series(np.nan, index=df.index)

        top = min(len(df), pmax_window)
        if top < 30:
            res["reason"] = f"僅 {len(df)} 列，不足 Pmax({pmax_window}) 最低 30"
            return res
        pmax_close = close_s.tail(top).replace(0, np.nan)
        pmax_hi = hi_s.tail(top).replace(0, np.nan)
        combined = pd.concat([pmax_close, pmax_hi], axis=1)
        daily_max = combined.max(axis=1, skipna=True).dropna()
        if daily_max.empty:
            res["reason"] = "無法計算 Pmax"
            return res
        Pm = float(daily_max.max())
        if not np.isfinite(Pm) or Pm <= 0:
            res["reason"] = f"Pm={Pm} 非合理正數"
            return res
        res["pm"] = Pm
        try:
            _pm_date_ts_m = daily_max.idxmax()
            _pm_slice_idx_m = pmax_close.index.get_loc(_pm_date_ts_m) if hasattr(pmax_close.index, "get_loc") else (list(pmax_close.index).index(_pm_date_ts_m) if _pm_date_ts_m in list(pmax_close.index) else None)
            res["pm_reverse_index"] = (top - 1 - int(_pm_slice_idx_m)) if (_pm_slice_idx_m is not None and isinstance(_pm_slice_idx_m, (int, np.integer))) else None
            res["pm_date"] = pd.Timestamp(_pm_date_ts_m).strftime("%Y-%m-%d")
        except Exception:
            res["pm_date"] = None
            res["pm_reverse_index"] = None
        idx_rows = []
        for i, v in enumerate(PMAX_20_FIXED_INDICES_M):
            idx_rows.append({"idx": i, "index": float(v), "pm_x_index": float(Pm * float(v))})
        res["index_rows"] = idx_rows

        idx_26 = []
        for i, v in enumerate(DOWNTREND_FACTORS):
            fv = float(v)
            idx_26.append({
                "idx": i,
                "index": fv,
                "pm_x_index": float(Pm * fv),
            })
        res["index_rows_26"] = idx_26
        res["index_rows_23"] = idx_26[:len(PMAX_23_FIXED_INDICES_M)]

        avg3 = close_s.rolling(window=avg_window, min_periods=avg_window).mean()
        dates_idx = pd.to_datetime(df.index)
        T = len(df)
        pick_start = max(0, T - recent_rows)
        n_pick = T - pick_start
        if n_pick <= 0:
            res["ok"] = True
            return res

        pick_close_arr = close_s.values[pick_start:T]
        pick_avg3_arr = avg3.values[pick_start:T]
        pick_tur_arr = tur_s.values[pick_start:T]
        pick_amp_arr = amp_s.values[pick_start:T]
        pick_dates_arr = dates_idx.values[pick_start:T]

        offsets_int = [int(k) for k in dev_offsets]
        dev_arrays = {}
        for k in offsets_int:
            if k == 0:
                avg3_ref_arr = avg3.values[pick_start:T]
            else:
                src_start = max(0, pick_start - k)
                src_slice = avg3.values[src_start:max(0, T - k)]
                pad = n_pick - len(src_slice)
                if pad > 0:
                    avg3_ref_arr = np.concatenate([np.full(pad, np.nan), src_slice])
                else:
                    avg3_ref_arr = src_slice.copy()
            diff = pick_close_arr - avg3_ref_arr
            div = np.divide(diff, avg3_ref_arr, out=np.full_like(diff, np.nan, dtype=float),
                            where=(np.isfinite(avg3_ref_arr) & (avg3_ref_arr != 0)))
            dev_arrays[k] = np.multiply(div, 100.0, out=np.full_like(div, np.nan, dtype=float),
                                        where=(np.isfinite(div)))

        best_err = float("inf")
        best_meta = {"date": None, "k": None, "value": None, "abs_err": None}
        t_rows = []
        close_finite = np.isfinite(pick_close_arr)
        for i in range(n_pick):
            ts = pick_dates_arr[i]
            try:
                date_s = pd.Timestamp(ts).strftime("%Y-%m-%d")
            except Exception:
                date_s = ""
            close_v = pick_close_arr[i] if (close_finite[i]) else None
            tur_raw = pick_tur_arr[i]
            tur_v = float(tur_raw) if (np.isfinite(tur_raw)) else None
            amp_raw = pick_amp_arr[i]
            amp_v = float(amp_raw) if (np.isfinite(amp_raw)) else None
            avg3_raw = pick_avg3_arr[i]
            avg3_t = float(avg3_raw) if (np.isfinite(avg3_raw) and avg3_raw != 0) else None
            dev_dict = {}
            for k in offsets_int:
                dv = dev_arrays[k][i]
                dev_dict[k] = float(dv) if np.isfinite(dv) else float("nan")
                if best_err > 0 and np.isfinite(dv):
                    err = abs(float(dv) - CAL_TARGET_RED_VALUE_M)
                    if err < best_err:
                        best_err = err
                        best_meta = {"date": date_s, "k": int(k), "value": float(dv), "abs_err": float(err)}
            # AvgDev = (Dev0 + Dev1 + Dev2 + Dev3 + Dev4 + Dev5) / 6
            _dev_flist_m = []
            for k in offsets_int:
                _dv = dev_dict.get(k)
                if _dv is not None and isinstance(_dv, float) and np.isfinite(_dv):
                    _dev_flist_m.append(float(_dv))
            if len(_dev_flist_m) == 6:
                avg_dev_m = float(sum(_dev_flist_m)) / 6.0
            else:
                avg_dev_m = float("nan")
            t_rows.append({
                "date": date_s,
                "close": float(close_v) if close_v is not None else None,
                "tur": tur_v,
                "amp": amp_v,
                "avg3_t": avg3_t,
                "dev": dev_dict,
                "avg_dev": avg_dev_m,
            })
        res["time_rows"] = t_rows
        if best_meta.get("date") is not None:
            res["cal_match"] = best_meta
        cp_rows_out = []
        for tr in t_rows:
            try:
                raw_cp = tr.get("close")
                if raw_cp is None:
                    cp_v = None
                else:
                    x = float(raw_cp)
                    cp_v = x if np.isfinite(x) else None
            except Exception:
                cp_v = None
            cp_rows_out.append({
                "date": tr.get("date") or "",
                "cp": cp_v,
                "tur": tr.get("tur"),
                "amp": tr.get("amp"),
            })
        res["cp_rows"] = cp_rows_out
        res["ok"] = True
        return res
    except Exception as exc:
        res["ok"] = False
        res["reason"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        return res


def calc_buy_point_matrix_m(df: pd.DataFrame,
                            pb_value: float,
                            recent_rows: int = 34):
    """手機版：上升趨勢買點參數矩陣（搭配圖3的34階上升係數）。
    Dev = round(CP / Pb, 3)；Pb*F = Pb × Factor；FactorDev = DatePb * FCPTORAmp"""
    res = {
        "ok": False,
        "reason": "",
        "pb": None,
        "index_rows_26": [],
        "index_rows_23": [],
        "cp_rows": [],
        "factor_dev_rows": [],
    }
    if df is None or df.empty:
        res["reason"] = "df empty"
        return res
    try:
        pb_v = float(pb_value) if pb_value is not None else 0.0
        if not np.isfinite(pb_v) or pb_v <= 0:
            res["reason"] = f"Pb={pb_v} 非合理正數，請至 CDM 參數設定輸入股價最低值"
            return res
        res["pb"] = pb_v

        df = df.copy()
        try:
            df.index = pd.to_datetime(df.index, errors="coerce")
            df = df.sort_index(ascending=True)
            df = df[df.index.notna()]
        except Exception:
            pass
        if "Close" not in df.columns:
            res["reason"] = "missing Close column"
            return res
        close_s = pd.to_numeric(df["Close"], errors="coerce")
        if "Turnover_Rate" in df.columns:
            tur_s = pd.to_numeric(df["Turnover_Rate"], errors="coerce")
        else:
            tur_s = pd.Series(np.nan, index=df.index)
        if "AMP" in df.columns:
            amp_s = pd.to_numeric(df["AMP"], errors="coerce")
        elif "High" in df.columns and "Low" in df.columns and "Close" in df.columns:
            amp_s = compute_safe_amplitude(df)
        else:
            amp_s = pd.Series(np.nan, index=df.index)

        idx_26 = []
        for i, v in enumerate(BUY_POINT_34_FACTORS_M):
            fv = float(v)
            idx_26.append({"idx": i, "index": fv, "pb_x_factor": float(pb_v * fv)})
        res["index_rows_26"] = idx_26
        res["index_rows_23"] = idx_26[:len(BUY_POINT_23_FACTORS_M)]

        T = len(df)
        pick_start = max(0, T - recent_rows)
        n_pick = T - pick_start
        if n_pick <= 0:
            res["ok"] = True
            return res
        pick_close_arr = close_s.values[pick_start:T]
        pick_tur_arr = tur_s.values[pick_start:T]
        pick_amp_arr = amp_s.values[pick_start:T]
        pick_dates_arr = pd.to_datetime(df.index).values[pick_start:T]
        cp_rows_cols = []
        factor_dev_rows = []
        close_finite = np.isfinite(pick_close_arr)
        for i in range(n_pick):
            ts = pick_dates_arr[i]
            try:
                date_s = pd.Timestamp(ts).strftime("%Y-%m-%d")
            except Exception:
                date_s = ""
            cp_v = float(pick_close_arr[i]) if close_finite[i] else None
            tur_raw = pick_tur_arr[i]
            tur_v = float(tur_raw) if np.isfinite(tur_raw) else None
            amp_raw = pick_amp_arr[i]
            amp_v = float(amp_raw) if np.isfinite(amp_raw) else None
            cp_rows_cols.append({"date": date_s, "cp": cp_v, "tur": tur_v, "amp": amp_v})

            f_idx = i if i < len(BUY_POINT_34_FACTORS_M) else (len(BUY_POINT_34_FACTORS_M) - 1)
            f_i = float(BUY_POINT_34_FACTORS_M[f_idx])
            date_pb_i = float(pb_v * f_i)

            fcpt = float("nan")
            if cp_v is not None and tur_v is not None and amp_v is not None:
                try:
                    fcpt = f_i * float(cp_v) * float(tur_v) * float(amp_v)
                    if not np.isfinite(fcpt):
                        fcpt = float("nan")
                except Exception:
                    fcpt = float("nan")
            fdev = float("nan")
            if np.isfinite(fcpt):
                try:
                    x = float(date_pb_i) * float(fcpt)
                    fdev = x if np.isfinite(x) else float("nan")
                except Exception:
                    fdev = float("nan")
            factor_dev_rows.append({
                "date": date_s, "factor_index": f_idx, "factor": f_i,
                "date_pb": date_pb_i,
                "fcpt_amp": fcpt if np.isfinite(fcpt) else None,
                "factor_dev": fdev if np.isfinite(fdev) else None,
            })
        res["cp_rows"] = cp_rows_cols
        res["factor_dev_rows"] = factor_dev_rows
        res["ok"] = True
        return res
    except Exception as exc:
        res["ok"] = False
        res["reason"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        return res


def _fmt_m(v, decimals: int = 2):
    if v is None:
        return "-"
    try:
        x = float(v)
        if not np.isfinite(x):
            return "-"
        return f"{x:.{decimals}f}"
    except Exception:
        return "-"


COT_5_FIXED_TI_M: list = [7, 14, 27, 57, 106]

_COT_MOBILE_CSS_FLAG_KEY = "__cot_mobile_css_injected_20260902__"
_COT_MOBILE_CSS = """
<style>
.cotm_wrap { width: 100%; margin: 4px 0 8px 0; display: block; }
.cotm_block { margin-bottom: 8px; }
.cotm_title { font-size: 12px; font-weight: 800; margin: 0 0 3px 0; color: #0f172a; }
.cotm_note { font-size: 10px; color: #475569; margin: 1px 0 3px 0; }
table.cotm_tbl { width: 100%; border-collapse: collapse; font-family: Arial, Helvetica, sans-serif; font-size: 11px; color: #0f172a; }
table.cotm_tbl th, table.cotm_tbl td { border: 1px solid #6cbf4b; padding: 5px 4px; text-align: right; background: #a3d977; vertical-align: middle; }
table.cotm_tbl th { background: #7fbf5a; font-weight: 700; text-align: left; white-space: nowrap; }
table.cotm_tbl td.cotm_label { background: #7fbf5a; font-weight: 700; text-align: left; white-space: nowrap; }
table.cotm_tbl td.cotm_empty { background: #ffffff; color: #94a3b8; border-color: #cbd5e1; text-align: center; }
table.cotm_tbl td.cotm_u { color: #166534; font-weight: 800; background: #bbf7d0; }
table.cotm_tbl td.cotm_d { color: #991b1b; font-weight: 800; background: #fecaca; }
table.cotm_tbl td.cotm_majority_u { color: #166534; font-weight: 900; background: #86efac; text-align: center; font-size: 12px; }
table.cotm_tbl td.cotm_majority_d { color: #991b1b; font-weight: 900; background: #f87171; text-align: center; font-size: 12px; }
.cotm_pos { color: #166534; font-weight: 700; }
.cotm_neg { color: #991b1b; font-weight: 700; }
</style>
"""


def _ensure_global_css_cot_mobile():
    if not st.session_state.get(_COT_MOBILE_CSS_FLAG_KEY, False):
        st.markdown(_COT_MOBILE_CSS, unsafe_allow_html=True)
        st.session_state[_COT_MOBILE_CSS_FLAG_KEY] = True


def _rate_m(v, decimals=3):
    try:
        x = float(v)
        if not np.isfinite(x):
            return "—"
        return f"{x * 100.0:.{decimals}f}%"
    except Exception:
        return "—"


def _direction_class_m(x):
    try:
        v = float(x)
        return "cotm_pos" if v >= 0 else "cotm_neg"
    except Exception:
        return "cotm_empty"


def calc_cot_ti5_vector_m(df: pd.DataFrame, ti_list: list = None):
    ti_list = list(ti_list) if ti_list is not None else list(COT_5_FIXED_TI_M)
    res = {
        "ok": False,
        "reason": "",
        "ti_list": list(ti_list),
        "last_date": None,
        "last_close": None,
        "cot_a_row": {},
        "ud_per_ti": {},
        "cot_b_row": {},
        "ud_majority": "",
        "trailing_nan_skipped": 0,
    }
    if df is None or df.empty:
        res["reason"] = "df empty"
        return res
    try:
        # Step 0: 強制 df index = DatetimeIndex + ASC（舊→新），避免 df 亂序或 DESC 時 tail(recent_rows) 抓錯 → 個股今天沒顯示
        df = df.copy()
        try:
            df.index = pd.to_datetime(df.index, errors="coerce")
            df = df.sort_index(ascending=True)
            df = df[df.index.notna()]
        except Exception:
            pass
        if "Close" not in df.columns:
            res["reason"] = "missing Close column"
            return res
        close_s = pd.to_numeric(df["Close"], errors="coerce").replace(0, np.nan)
        N = len(close_s)
        if N < 2:
            res["reason"] = "N < 2"
            return res
        valid_arr_finite = np.isfinite(close_s.to_numpy(dtype=float, copy=False))
        valid_positions = np.flatnonzero(valid_arr_finite)
        if valid_positions.size == 0:
            res["reason"] = "no valid Close (all rows NaN/0)"
            return res
        n = int(valid_positions[-1])
        skipped = (N - 1) - n
        res["trailing_nan_skipped"] = int(skipped)
        pn_val = float(close_s.iloc[n])
        pn = float(pn_val)
        try:
            ts = close_s.index[n]
            res["last_date"] = pd.Timestamp(ts).strftime("%Y-%m-%d")
        except Exception:
            res["last_date"] = None
        res["last_close"] = pn
        close_arr = close_s.to_numpy(dtype=float, copy=False)
        cot_a: dict = {}
        ud_per: dict = {}
        cot_b: dict = {}
        u_cnt = 0
        d_cnt = 0
        for ti in ti_list:
            ti_i = int(ti)
            if ti_i <= 0:
                cot_a[ti] = float("nan")
                ud_per[ti] = ""
                cot_b[ti] = float("nan")
                continue
            src = n - ti_i
            if src < 0:
                cot_a[ti] = float("nan")
                ud_per[ti] = ""
                cot_b[ti] = float("nan")
                continue
            base = float(close_arr[src])
            if not np.isfinite(base) or base <= 0:
                cot_a[ti] = float("nan")
                ud_per[ti] = ""
                cot_b[ti] = float("nan")
                continue
            w = close_arr[src:(n + 1)]
            w_f = w[np.isfinite(w)]
            if w_f.size == 0:
                cot_a[ti] = float("nan")
                ud_per[ti] = ""
                cot_b[ti] = float("nan")
                continue
            w_min = float(np.min(w_f))
            w_max = float(np.max(w_f))
            diff_a = pn - base
            cot_a[ti] = (diff_a / base) / float(ti_i)
            if pn > base:
                direction = "U"
                u_cnt += 1
                cot_b[ti] = ((pn - w_min) / w_min) / float(ti_i) if (np.isfinite(w_min) and w_min > 0) else float("nan")
            elif pn < base:
                direction = "D"
                d_cnt += 1
                cot_b[ti] = ((pn - w_max) / w_max) / float(ti_i) if (np.isfinite(w_max) and w_max > 0) else float("nan")
            else:
                direction = ""
                cot_b[ti] = float("nan")
            ud_per[ti] = direction
        res["cot_a_row"] = cot_a
        res["ud_per_ti"] = ud_per
        res["cot_b_row"] = cot_b
        if u_cnt > d_cnt:
            res["ud_majority"] = "U"
        elif d_cnt > u_cnt:
            res["ud_majority"] = "D"
        else:
            res["ud_majority"] = ""
        res["ok"] = True
        return res
    except Exception as exc:
        res["ok"] = False
        res["reason"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        return res


def render_cot_2blocks_m(cot_matrix, prefix: str = "cotm_"):
    if cot_matrix is None:
        st.info("COT：未產生數據")
        return
    if not cot_matrix.get("ok"):
        st.info(f"COT 未產生：{cot_matrix.get('reason') or ''}")
        return
    ti_list = list(cot_matrix.get("ti_list") or COT_5_FIXED_TI_M)
    short_labels = {7: "C7", 14: "C14", 27: "C27", 57: "C57", 106: "C106"}
    cot_a = cot_matrix.get("cot_a_row") or {}
    ud_per = cot_matrix.get("ud_per_ti") or {}
    cot_b = cot_matrix.get("cot_b_row") or {}
    ud_maj = str(cot_matrix.get("ud_majority") or "")
    last_dt = cot_matrix.get("last_date")
    last_cp = cot_matrix.get("last_close")
    _ensure_global_css_cot_mobile()
    parts = []
    parts.append(f'<div class="{prefix}wrap">')
    parts.append(f'<div class="{prefix}block">')
    parts.append(f'<div class="{prefix}title">🟩 COT 每日化速率（TI {str(ti_list)}）</div>')
    if last_dt is not None and last_cp is not None:
        parts.append(f'<div class="{prefix}note">Pn CP={_fmt_m(last_cp,1)}｜((Pn−(Pn−TI))/(Pn−TI))/TI（%/日，3 小數）</div>')
    parts.append(f'<table class="{prefix}tbl">')
    hdr_a = ["<th>指標</th>"] + [f"<th>{short_labels.get(ti, f'C{ti}')}</th>" for ti in ti_list]
    parts.append(f"<thead><tr>{''.join(hdr_a)}</tr></thead><tbody>")
    row_a = [f'<td class="{prefix}label">COT</td>']
    for ti in ti_list:
        v = cot_a.get(ti)
        if v is None or (isinstance(v, float) and not np.isfinite(v)) or pd.isna(v):
            row_a.append(f'<td class="{prefix}empty">—</td>')
        else:
            cls = _direction_class_m(v)
            row_a.append(f'<td class="{cls}">{_rate_m(v, 3)}</td>')
    parts.append(f"<tr>{''.join(row_a)}</tr>")
    parts.append("</tbody></table></div>")
    parts.append(f'<div class="{prefix}block">')
    parts.append(f'<div class="{prefix}title">🟩 趨勢點擇 U/D（U=窗口min；D=窗口max）</div>')
    parts.append(f'<div class="{prefix}note">U/D 格 = 5 TI 多數決</div>')
    parts.append(f'<table class="{prefix}tbl">')
    hdr_b = ["<th>U/D</th>"] + [f"<th>{short_labels.get(ti, f'C{ti}')}</th>" for ti in ti_list]
    parts.append(f"<thead><tr>{''.join(hdr_b)}</tr></thead><tbody>")
    if ud_maj == "U":
        maj_cell = f'<td class="{prefix}majority_u">U</td>'
    elif ud_maj == "D":
        maj_cell = f'<td class="{prefix}majority_d">D</td>'
    else:
        maj_cell = f'<td class="{prefix}empty">—</td>'
    row_b = [maj_cell]
    for ti in ti_list:
        d = str(ud_per.get(ti) or "")
        v = cot_b.get(ti)
        if v is None or (isinstance(v, float) and not np.isfinite(v)) or pd.isna(v):
            row_b.append(f'<td class="{prefix}empty">—</td>')
        else:
            if d == "U":
                cls = f"{prefix}u"
            elif d == "D":
                cls = f"{prefix}d"
            else:
                cls = _direction_class_m(v)
            row_b.append(f'<td class="{cls}">{_rate_m(v, 3)}</td>')
    parts.append(f"<tr>{''.join(row_b)}</tr>")
    parts.append("</tbody></table></div>")
    parts.append("</div>")
    st.markdown("".join(parts), unsafe_allow_html=True)


def _f2_ensure_global_css_m():
    try:
        if st.session_state.get(_F2_CSS_TABLE_INJECTED_KEY_M):
            return
    except Exception:
        pass
    try:
        st.markdown(_F2_GLOBAL_CSS_M, unsafe_allow_html=True)
    except Exception:
        pass
    try:
        st.session_state[_F2_CSS_TABLE_INJECTED_KEY_M] = True
    except Exception:
        pass


def _f2_fmt_num_m(v, digits, fallback: str = "-") -> str:
    try:
        if v is None:
            return fallback
        x = float(v)
        if not np.isfinite(x):
            return fallback
        return f"{x:.{int(digits)}f}"
    except Exception:
        return fallback


def _f2_short_date_m(ds, fallback: str = "") -> str:
    """Render 2026-09-09 -> 26/9/9  (yy/m/d, no leading zeros for mobile F2 tight layout)."""
    try:
        if ds is None:
            return fallback
        s = str(ds).strip()
        if not s:
            return fallback
        parts = [p for p in s.replace("/", "-").split("-") if p != ""]
        if len(parts) == 3:
            y, m, d = parts
            yy = y[-2:] if len(y) >= 2 else y
            mm = m.lstrip("0") or "0"
            dd = d.lstrip("0") or "0"
            return f"{yy}/{mm}/{dd}"
        return s
    except Exception:
        return fallback or str(ds or "")


def render_f2_23x6_matrix_m(matrix, expand_rows: int = 34, expand_cols: int = 34,
                            prefix: str = "f2m_", title_extra: str = ""):
    if matrix is None:
        st.info("下降趨勢 34行矩陣：未產生數據")
        return
    if not matrix.get("ok"):
        st.info(f"下降趨勢 34行矩陣未產生：{matrix.get('reason') or ''}")
        return
    idx_rows = list(matrix.get("index_rows_26") or matrix.get("index_rows_23") or [])
    cp_rows = list(matrix.get("cp_rows") or [])
    if not idx_rows:
        st.info("下降趨勢 34行矩陣：缺少 Factor 列")
        return
    try:
        expand_rows_i = max(1, min(int(expand_rows or 34), 100))
    except Exception:
        expand_rows_i = 34
    try:
        expand_cols_i = max(1, min(int(expand_cols or 20), 40))
    except Exception:
        expand_cols_i = 20
    render_rows_i = min(expand_rows_i, 34)
    if len(idx_rows) < expand_rows_i:
        pad = expand_rows_i - len(idx_rows)
        last_idx = list(idx_rows)
        extra = []
        base_factor = float(last_idx[-1].get("index") or 0.0) if last_idx else 0.0
        step = 0.021
        pm_v_pad = float(matrix.get("pm") or 0.0)
        for i in range(pad):
            nf = max(0.0, base_factor - step * (i + 1))
            extra.append({
                "idx": len(last_idx) + i,
                "index": nf,
                "pm_x_index": float(pm_v_pad * nf) if pm_v_pad > 0 else 0.0,
            })
        idx_rows = last_idx + extra
    elif len(idx_rows) > expand_rows_i:
        idx_rows = list(idx_rows[:expand_rows_i])
    # 右側 4 欄 × 26 列：依日期 DESC（新→舊），#1 = 最新/今日（搭配 Factor 遞降最上方 = 最大 Factor）
    date_cols_asc = list(cp_rows[-render_rows_i:]) if len(cp_rows) > render_rows_i else list(cp_rows)
    date_cols = list(reversed(date_cols_asc))
    # Factor 遞降排列：#1 最大 Factor → #26 最小 Factor，搭配 date_cols DESC 一對一對齊
    idx_disp = list(idx_rows[:render_rows_i])
    _f2_ensure_global_css_m()
    pm_v = matrix.get("pm")
    try:
        today_dm = pd.Timestamp.today().strftime("%y/%m/%d")
    except Exception:
        today_dm = ""
    if len(date_cols) > 0:
        try:
            last_dm = pd.Timestamp(date_cols[0].get("date")).strftime("%y/%m/%d")
        except Exception:
            last_dm = ""
    else:
        last_dm = ""
    title = (
        f"📋 股價下降趨勢 34行矩陣（最近 {len(date_cols)} 交易日；"
        f"Factor 遞增排列（0.035 → 0.953）；"
        f"日期依 DESC（新→舊）；最上列 = 最小 Factor + 當日最新參數；"
        f"今日={today_dm} / 資料最後日期={last_dm}；"
        f"含表頭共 {render_rows_i+1} 列；8 欄完整橫向）"
    )
    if title_extra:
        title += f" · {title_extra}"
    st.markdown(f'<div class="{prefix}wrap"><div class="{prefix}title">{title}</div>', unsafe_allow_html=True)
    try:
        if pm_v is not None:
            try:
                st.markdown(f'<div class="{prefix}note">Pmax(212)={float(pm_v):.2f} · Index/Pm×Index 固定不變</div>', unsafe_allow_html=True)
            except Exception:
                pass
    except Exception:
        pass
    parts = []
    parts.append(f'<table class="{prefix}tbl">')
    head = [
        "<th class='idx-cell'>#</th>",
        "<th class='factor-cell'>Factor</th>",
        "<th class='pmf-cell'>Pm*F</th>",
        "<th class='dev-col'>Dev</th>",
        "<th class='date-col'>Date</th>",
        "<th class='cp-col'>CP</th>",
        "<th class='tur-col'>TUR</th>",
        "<th class='amp-col'>Amp</th>",
    ]
    parts.append(f"<thead><tr>{''.join(head)}</tr></thead><tbody>")
    n = render_rows_i
    for i in range(n):
        r = idx_disp[i] if i < len(idx_disp) else None
        if r is None:
            cells = [f"<td class='idx-cell'>{i + 1}</td>",
                     "<td class='factor-cell'>-</td>",
                     "<td class='pmf-cell'>-</td>",
                     "<td class='dev-cell'>-</td>"]
        else:
            cells = [
                f"<td class='idx-cell'>{i + 1}</td>",
                f"<td class='factor-cell'>{_f2_fmt_num_m(r.get('index'), 3)}</td>",
                f"<td class='pmf-cell'>{_f2_fmt_num_m(r.get('pm_x_index'), 2)}</td>",
            ]
            try:
                _pm_val_m = float(matrix.get("pm") or 0.0)
            except Exception:
                _pm_val_m = 0.0
            _dev_val_m = None
            d_cp_m = date_cols[i] if i < len(date_cols) else None
            if d_cp_m is not None and _pm_val_m > 0:
                try:
                    _cp_raw_m = d_cp_m.get("cp")
                    if _cp_raw_m is not None:
                        _x_m = float(_cp_raw_m)
                        if np.isfinite(_x_m) and np.isfinite(_pm_val_m):
                            _dev_val_m = round(_x_m / _pm_val_m, 3)
                except Exception:
                    _dev_val_m = None
            cells.append(f"<td class='dev-cell'>{_f2_fmt_num_m(_dev_val_m, 3)}</td>")
        # 右側四欄：依日期 ASC，最末列 i=20 → 最新/今日
        d = date_cols[i] if i < len(date_cols) else None
        if d is not None:
            cells += [
                f"<td class='date-cell'>{_f2_short_date_m(d.get('date') or '')}</td>",
                f"<td class='cp-cell'>{_f2_fmt_num_m(d.get('cp'), 2)}</td>",
                f"<td class='tur-cell'>{_f2_fmt_num_m(d.get('tur'), 4)}</td>",
                f"<td class='amp-cell'>{_f2_fmt_num_m(d.get('amp'), 2)}</td>",
            ]
        else:
            cells += ["<td class='date-cell'></td>",
                      "<td class='cp-cell'></td>",
                      "<td class='tur-cell'></td>",
                      "<td class='amp-cell'></td>"]
        row_cls = "" if (i % 2 == 0) else "row-alt"
        parts.append(f"<tr class='{row_cls}'>{''.join(cells)}</tr>")
    parts.append("</tbody></table>")
    st.markdown("".join(parts), unsafe_allow_html=True)
    st.markdown("</div>", unsafe_allow_html=True)


_BUY_CSS_MOBILE_INJECTED_KEY = "__buy_point_26x7_table_css_injected_m_20261008__"
_BUY_GLOBAL_CSS_MOBILE = """
<style>
.buym_wrap { width: 100%; margin: 4px 0 8px 0; }
.buym_title { font-weight: 700; margin: 2px 0 4px 0; font-size: 13px; }
.buym_note { color: #666; font-size: 11px; margin: 2px 0 4px 0; }
.buym_tbl { border-collapse: collapse; width: 100%; table-layout: fixed; font-size: 11px; line-height: 1.15; }
.buym_tbl th, .buym_tbl td {
    border: 1px solid #cdd6d5; padding: 3px 4px; text-align: right; vertical-align: middle;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    height: 22px; line-height: 15px;
}
.buym_tbl th { background: #c7e9c0; text-align: center; font-weight: 700; height: 24px; }
.buym_tbl .factor-cell { text-align: right; background: #f7fff5; width: 48px; }
.buym_tbl .dev-col { text-align: right; background: #f7fff5; width: 56px; }
.buym_tbl .date-col { text-align: center; width: 96px; }
.buym_tbl .pbf-col { text-align: right; background: #eafbe2; font-weight: 700; width: 60px; }
.buym_tbl .cp-col { width: 60px; }
.buym_tbl .tur-col { width: 58px; }
.buym_tbl .amp-col { width: 56px; }
.buym_tbl tr.row-alt td { background: #fafff8; }
.buym_tbl tr.row-alt td.factor-cell { background: #eefbe8; }
.buym_tbl tr.row-alt td.pbf-col { background: #dff7d4; }
.buym_tbl tr.row-alt td.dev-col { background: #eefbe8; }
</style>
"""


def _buy_ensure_global_css_mobile():
    try:
        if st.session_state.get(_BUY_CSS_MOBILE_INJECTED_KEY):
            return
    except Exception:
        pass
    try:
        st.markdown(_BUY_GLOBAL_CSS_MOBILE, unsafe_allow_html=True)
    except Exception:
        pass
    try:
        st.session_state[_BUY_CSS_MOBILE_INJECTED_KEY] = True
    except Exception:
        pass


def render_buy_point_matrix_m(matrix, expand_rows: int = 34,
                              prefix: str = "buym_", title_extra: str = ""):
    """手機版：34行 × 7欄上升趨勢矩陣。Factor/Dev/Date/Pb*F/CP/TOR/Amp。
    Dev=round(CP/Pb,3)；Pb*F=Pb×Factor；FactorDev=DatePb*FCPTORAmp 供後續判斷。"""
    if matrix is None:
        st.info("上升趨勢 34×7 矩陣：未產生數據")
        return
    if not matrix.get("ok"):
        st.info(f"上升趨勢 34×7 矩陣未產生：{matrix.get('reason') or ''}")
        return
    idx_rows = list(matrix.get("index_rows_26") or matrix.get("index_rows_23") or [])
    cp_rows = list(matrix.get("cp_rows") or [])
    if not idx_rows:
        st.info("上升趨勢 34×7 矩陣：缺少 Factor 列")
        return
    try:
        expand_rows_i = max(1, min(int(expand_rows or 34), 100))
    except Exception:
        expand_rows_i = 34
    render_rows_i = min(expand_rows_i, 34)
    if len(idx_rows) < render_rows_i:
        last_idx = idx_rows[-1] if idx_rows else {"index": 0.0, "pb_x_factor": 0.0}
        extra = []
        for k in range(render_rows_i - len(idx_rows)):
            extra.append({"idx": len(idx_rows) + k,
                          "index": last_idx.get("index", 0.0),
                          "pb_x_factor": last_idx.get("pb_x_factor", 0.0)})
        idx_rows = idx_rows + extra
    elif len(idx_rows) > expand_rows_i:
        idx_rows = list(idx_rows[:expand_rows_i])
    date_cols_asc = list(cp_rows[-34:]) if len(cp_rows) > 34 else list(cp_rows)
    date_cols = list(reversed(date_cols_asc))
    idx_disp = list(idx_rows[:render_rows_i])

    _buy_ensure_global_css_mobile()
    pb_v = matrix.get("pb")
    try:
        today_d = pd.Timestamp.today().strftime("%y/%m/%d")
    except Exception:
        today_d = ""
    if len(date_cols) > 0:
        try:
            last_d = pd.Timestamp(date_cols[0].get("date")).strftime("%y/%m/%d")
        except Exception:
            last_d = ""
    else:
        last_d = ""
    title = f"🟢 股價上升趨勢 34×7 矩陣（{len(date_cols)}日；Factor 1.050→28.607；今日={today_d}，最後={last_d}）"
    if title_extra:
        title += f" · {title_extra}"
    st.markdown(f'<div class="{prefix}wrap"><div class="{prefix}title">{title}</div>', unsafe_allow_html=True)
    try:
        note = ""
        if pb_v is not None:
            try:
                note += f"Pb(股價最低值)={float(pb_v):.2f} · Pb×Factor 固定 · Dev=CP/Pb round 3"
            except Exception:
                pass
        if note:
            st.markdown(f'<div class="{prefix}note">{note}</div>', unsafe_allow_html=True)
    except Exception:
        pass
    parts = []
    parts.append(f'<table class="{prefix}tbl">')
    head = [
        "<th class='factor-cell'>Factor</th>",
        "<th class='dev-col'>Dev</th>",
        "<th class='date-col'>Date</th>",
        "<th class='pbf-col'>Pb*F</th>",
        "<th class='cp-col'>CP</th>",
        "<th class='tur-col'>TOR</th>",
        "<th class='amp-col'>Amp</th>",
    ]
    parts.append(f"<thead><tr>{''.join(head)}</tr></thead><tbody>")
    n = render_rows_i
    for i in range(n):
        r = idx_disp[i] if i < len(idx_disp) else None
        if r is None:
            cells = ["<td class='factor-cell'>-</td>", "<td class='dev-col'>-</td>"]
        else:
            cells = [f"<td class='factor-cell'>{_f2_fmt_num_m(r.get('index'), 3)}</td>"]
            try:
                _pb_val = float(matrix.get("pb") or 0.0)
            except Exception:
                _pb_val = 0.0
            _dev_val = None
            d_cp = date_cols[i] if i < len(date_cols) else None
            if d_cp is not None and _pb_val > 0:
                try:
                    _cp_raw = d_cp.get("cp")
                    if _cp_raw is not None:
                        _x = float(_cp_raw)
                        if np.isfinite(_x) and np.isfinite(_pb_val) and _pb_val > 0:
                            _dev_val = round(_x / _pb_val, 3)
                except Exception:
                    _dev_val = None
            cells.append(f"<td class='dev-col'>{_f2_fmt_num_m(_dev_val, 3)}</td>")
        d = date_cols[i] if i < len(date_cols) else None
        if d is not None:
            cells += [f"<td class='date-col'>{_f2_short_date_m(d.get('date') or '')}</td>"]
            if r is not None:
                cells.append(f"<td class='pbf-col'>{_f2_fmt_num_m(r.get('pb_x_factor'), 2)}</td>")
            else:
                cells.append("<td class='pbf-col'>-</td>")
            cells += [
                f"<td class='cp-col'>{_f2_fmt_num_m(d.get('cp'), 2)}</td>",
                f"<td class='tur-col'>{_f2_fmt_num_m(d.get('tur'), 4)}</td>",
                f"<td class='amp-col'>{_f2_fmt_num_m(d.get('amp'), 2)}</td>",
            ]
        else:
            cells += ["<td class='date-col'></td>"]
            if r is not None:
                cells.append(f"<td class='pbf-col'>{_f2_fmt_num_m(r.get('pb_x_factor'), 2)}</td>")
            else:
                cells.append("<td class='pbf-col'>-</td>")
            cells += ["<td class='cp-col'></td>",
                      "<td class='tur-col'></td>",
                      "<td class='amp-col'></td>"]
        row_cls = "" if (i % 2 == 0) else "row-alt"
        parts.append(f"<tr class='{row_cls}'>{''.join(cells)}</tr>")
    parts.append("</tbody></table>")
    st.markdown("".join(parts), unsafe_allow_html=True)
    st.markdown("</div>", unsafe_allow_html=True)


def render_pmax_index6_panel_m(matrix, prefix: str = "p6m_"):
    """手機版：垂直堆疊。時序 6 Dev 在上；20 格點在下包 st.expander 預設折疊。
    2026-08-29 性能優化：CSS 全局只注入一次（st.session_state flag），
    避免每次 rerun 重複 ~1.8KB inline style。20 格點 HTML 先拼好再傳入 expander，
    不額外複製。"""
    if matrix is None:
        st.info("Pmax 20×6 矩陣：未產生數據")
        return
    if not matrix.get("ok"):
        st.info(f"Pmax 20×6 矩陣未產生：{matrix.get('reason') or ''}")
        return
    Pm = matrix.get("pm")
    idx_rows = list(matrix.get("index_rows") or [])
    t_rows = list(matrix.get("time_rows") or [])
    offsets = list(matrix.get("dev_offsets") or [0, 1, 2, 3, 4, 5])
    cal_match = matrix.get("cal_match") or {}
    cal_date = cal_match.get("date")
    cal_k = cal_match.get("k")
    if not idx_rows or not t_rows or Pm is None:
        st.info("Pmax 20×6 矩陣：缺少必要欄位")
        return
    _ensure_global_css_pmax_index6_mobile()
    # 第一區：時序 6 Dev（手機優先顯示）
    parts = []
    parts.append(f'<div class="{prefix}title">🟦 最近 {len(t_rows)} 日 · 6 個時間視角 Dev(%)</div>')
    mdate = cal_match.get("date")
    mk = cal_match.get("k")
    mval = cal_match.get("value")
    merr = cal_match.get("abs_err")
    if mdate is not None and mk is not None and mval is not None and merr is not None and float(merr) < 0.5:
        parts.append(f'<div class="{prefix}note">Devk=(Close[t]−Avg3[t−k])/Avg3[t−k]·100%｜🎯 {mdate} Dev{mk}={float(mval):+.4f}%（目標 {CAL_TARGET_RED_VALUE_M}，誤差 {float(merr):.4f}）</div>')
    else:
        parts.append(f'<div class="{prefix}note">Devk=(Close[t]−Avg3[t−k])/Avg3[t−k]·100%（M1 向歷史偏移 k，禁止未來函數）</div>')
    parts.append(f'<table class="{prefix}tbl">')
    head_row = ["<th class='p6m-date-col'>Date</th><th class='p6m-close-col'>C</th><th class='p6m-tur-col'>T</th><th class='p6m-amp-col'>A(%)</th><th class='p6m-avg-col'>AD</th>"]
    for k in offsets:
        head_row.append(f"<th class='p6m-dev-col'>D{k}</th>")
    parts.append(f"<thead><tr>{''.join(head_row)}</tr></thead><tbody>")
    for r in t_rows:
        ds = r.get("date") or ""
        is_cal_date = (cal_date is not None and ds == cal_date)
        dev = r.get("dev") or {}
        avg_dev_v = r.get("avg_dev")
        cells = [
            f"<td class='date-cell'>{_f2_short_date_m(ds)}</td>",
            f"<td>{_fmt_m(r.get('close'), 1)}</td>",
            f"<td>{_fmt_m(r.get('tur'), 2)}</td>",
            f"<td>{_fmt_m(r.get('amp'), 1)}</td>",
        ]
        # AvgDev (AD) cell between Amp and D0
        if avg_dev_v is None or (isinstance(avg_dev_v, float) and not np.isfinite(avg_dev_v)) or pd.isna(avg_dev_v):
            cells.append("<td class='empty'>—</td>")
        else:
            _avg_cls_m = "dev-pos" if float(avg_dev_v) >= 0 else "dev-neg"
            cells.append(f"<td class='{_avg_cls_m}' style='font-weight:700;'>{float(avg_dev_v):+.1f}%</td>")
        for k in offsets:
            v = dev.get(int(k))
            if v is None or (isinstance(v, float) and not np.isfinite(v)) or pd.isna(v):
                cells.append("<td class='empty'>—</td>")
                continue
            cls = "dev-pos" if float(v) >= 0 else "dev-neg"
            extra_cls = ""
            if is_cal_date and cal_k is not None and int(k) == int(cal_k):
                extra_cls = " cal-red-box"
            cells.append(f"<td class='{cls}{extra_cls}'>{float(v):+.1f}%</td>")
        parts.append(f"<tr>{''.join(cells)}</tr>")
    parts.append("</tbody></table>")
    st.markdown("".join(parts), unsafe_allow_html=True)
    st.write("")
    # 第二區：20 格點（手機版 2026-09-02 永久展開（圖1紅字要求：擴展顯示20行數據）；格點 HTML 先組裝再輸出
    p2 = []
    p2.append(f'<div class="{prefix}title">Index × Pm</div>')
    p2.append(f'<table class="{prefix}tbl">')
    p2.append("<thead><tr><th>#</th><th>Index</th><th>Pm×I</th></tr></thead><tbody>")
    for r in idx_rows:
        p2.append(f"<tr><td class='base-cell'>{int(r['idx'])+1}</td>"
                  f"<td>{float(r['index']):.3f}</td>"
                  f"<td>{float(r['pm_x_index']):.2f}</td></tr>")
    p2.append("</tbody></table>")
    grid_html = "".join(p2)
    with st.expander(f"🟩 20 固定格點 (Pmax(212)={float(Pm):.2f}) — 永久展開 20 行", expanded=True):
        st.markdown(grid_html, unsafe_allow_html=True)


# --- Session State 初始化 ---
# ☢️ 手機 Session KeyError 修復 #3：同桌面，雙重強制補缺
import datetime as _ss_guard_dt_m2
_ss_mobile_items = [
    ("ref_date", _ss_guard_dt_m2.date.today()),
    ("current_view", ""),
]
try:
    for _k_mi, _v_mi in _ss_mobile_items:
        try:
            if _k_mi not in st.session_state:
                try:
                    st.session_state[_k_mi] = _v_mi
                except Exception:
                    try:
                        setattr(st.session_state, _k_mi, _v_mi)
                    except Exception:
                        pass
        except Exception:
            try:
                st.session_state[_k_mi] = _v_mi
            except Exception:
                pass
except Exception:
    try:
        for _km2, _vm2 in _SS_REQUIRED_DEFAULTS_M.items():
            try:
                st.session_state[_km2] = _vm2
            except Exception:
                pass
    except Exception:
        pass

# ☢️ 卡死修復 5：Session 初始化後立即注入全局 CSS + 骨架標題（避免：st.set_page_config → 空 → Streamlit 前端以為還在 loading → Stop/Share 閃爍但沒骨架 → 全黑頁）
# 同時把 CSS 從頂層移出（卡死修復 4），避免 import 階段開始輸出 head
try:
    _inject_global_css_once_m()
except Exception as _e_css_inject:
    import logging as _lg_css_inject
    _lg_css_inject.getLogger(__name__).warning("Mobile global css inject failed: %s", _e_css_inject)
# 先噴最小可見骨架（避免全黑）
try:
    st.caption(f"📈 港股 SMA v9.7 · 加載中...")
except Exception:
    pass

# ===== [改动3] 侧边栏重构 =====
if not is_mobile:
    # ===== 桌面端侧边栏 =====
    with st.sidebar:
        st.header("HK Stock Analysis")
        try:
            _build_cap_m = (
                f"🛠️ Build: {_APP_BUILD_M.get('commit','?')}  "
                f"| yfinance: {_APP_BUILD_M.get('yf_version','?')}  "
                f"| {_APP_BUILD_M.get('time','?')}"
            )
            st.caption(_build_cap_m)
            st.caption("💡 如果沒看到上面 Build 號 = Streamlit 仍在跑舊版！請做 Clear cache + Redeploy")
        except Exception:
            pass
        
        with st.expander("✈️ Telegram 設定", expanded=False):
            try:
                _telegram_secrets = st.secrets.get("telegram", {})
            except StreamlitSecretNotFoundError:
                _telegram_secrets = {}
            def_token = str(_telegram_secrets.get("token", ""))
            def_chat_id = str(_telegram_secrets.get("chat_id", ""))
            tg_token = st.text_input("Bot Token", value=def_token, type="password")
            tg_chat_id = st.text_input("Chat ID", value=def_chat_id)
            
            if st.button("🚀 發送單股報告", type="primary"):
                if st.session_state.current_view and tg_token and tg_chat_id:
                    yt = get_yahoo_ticker(st.session_state.current_view)
                    with st.spinner("分析中..."):
                        try:
                            d = yf.download(yt, period="2y", progress=False, auto_adjust=False)
                            if isinstance(d.columns, pd.MultiIndex): 
                                d.columns = d.columns.get_level_values(0)
                            try:
                                t_obj = yf.Ticker(yt)
                                share_base = get_turnover_share_base(t_obj)
                                d, _, _ = apply_turnover_rate(d, share_base)
                            except Exception:
                                pass
                            if len(d) > 50:
                                w = get_watchlist_from_db()
                                st.info("Telegram 功能在此版本中简化了")
                            else: 
                                st.error("數據不足")
                        except Exception as e: 
                            st.error(str(e))
                else:
                    st.toast("請先選擇股票並設定 Token", icon="⚠️")
        
        st.divider()
        
        new_date = st.date_input("基準日期", value=st.session_state.ref_date)
        if new_date != st.session_state.ref_date:
            st.session_state.ref_date = new_date
            st.rerun()
        
        search_input = st.text_input("輸入股票代號", placeholder="例如: 700", key="search_bar")
        if search_input:
            cleaned = clean_ticker_input(search_input)
            if cleaned: st.session_state.current_view = cleaned
        
        st.divider()
        
        watchlist_data = get_watchlist_from_db()
        watchlist_list = list(watchlist_data.keys()) if watchlist_data else []

        st.subheader(f"我的收藏 ({len(watchlist_list)})")
        _tip_m = (f"🎯 渲染模式：原生 HTML form inline-flex（V9，保證同行不拆行）  "
                  f"|  Build: {_APP_BUILD_M.get('commit','?')}  "
                  f"|  yfinance: {_APP_BUILD_M.get('yf_version','?')}{'  [1.x detected → native requests fallback 🔥]' if _YF_IS_BROKEN_V1_M else ''}")
        st.caption(_tip_m)
        if watchlist_list:
            for ticker in watchlist_list:
                _btns_style_m = (
                    "display:flex;flex-direction:row;flex-wrap:nowrap;"
                    "align-items:stretch;gap:6px;width:100%;margin:0 0 6px 0;"
                )
                _nav_style_m = (
                    "flex:1 1 auto;min-width:0;height:44px;font-size:16px;"
                    "font-weight:600;border:1px solid rgba(49,51,63,0.2);border-radius:6px;"
                    "background-color:#FFFFFF;color:#31333F;cursor:pointer;"
                    "white-space:nowrap;padding:4px 10px;"
                )
                _del_style_m = (
                    "flex:0 0 48px;width:48px;height:44px;font-size:18px;"
                    "border:1px solid rgba(49,51,63,0.2);border-radius:6px;"
                    "background-color:#FFFFFF;color:#d9534f;cursor:pointer;"
                    "white-space:nowrap;padding:0;"
                )
                _html_m = f"""
                <form method="get" style="{_btns_style_m}" onsubmit="return true;">
                  <input type="hidden" name="wl_ticker" value="{ticker}">
                  <button type="submit" name="wl_action" value="nav" style="{_nav_style_m}">{ticker}</button>
                  <button type="submit" name="wl_action" value="del" style="{_del_style_m}" title="取消收藏 {ticker}">🗑️</button>
                </form>
                """
                st.markdown(_html_m, unsafe_allow_html=True)
        else:
            st.caption("暫無收藏")
        
        st.divider()
        if st.button("🏠 回到總覽 (Overview)", use_container_width=True):
            st.session_state.current_view = ""
            st.rerun()
        
        st.divider()
        sma1 = st.number_input("SMA 1", value=20)
        sma2 = st.number_input("SMA 2", value=50)

        st.divider()
        try:
            _a1_token_m = _a1_read_gh_token_m()
            if not _a1_token_m:
                _a1_html_m = """
                <details>
                  <summary style="cursor:pointer;color:#6b7280;">⚪ A1: 未設定 GH_PAT (skip)</summary>
                  <div style="margin-top:8px;font-size:12px;color:#6b7280;">
                    Cloud 端請至 Streamlit Secrets 設定 <code>GH_PAT</code>；
                    本機請設定環境變數。未設定時自動退回舊 live Yahoo 模式。
                  </div>
                </details>
                """
            elif _ARTIFACT_SYNC_OK_M:
                _a1_html_m = f"""
                <details>
                  <summary style="cursor:pointer;color:#16a34a;">🟢 A1 Synced @ {_ARTIFACT_LAST_SYNC_TS_M or 'N/A'}</summary>
                  <div style="margin-top:8px;font-size:12px;color:#374151;">
                    cached = {_ARTIFACT_CACHED_N_M} 支 | mode = cache-hit (L2 SQLite)
                    <br>TTL = 9 min | artifact = <code>{_GH_ARTIFACT_NAME_M}</code>
                  </div>
                </details>
                """
            else:
                _err_m = _ARTIFACT_LAST_ERROR_M or "unknown error"
                _a1_html_m = f"""
                <details>
                  <summary style="cursor:pointer;color:#ca8a04;">🟡 A1 sync failed | fallback live mode</summary>
                  <div style="margin-top:8px;font-size:12px;color:#6b7280;">
                    reason = {_err_m}
                    <br>下次首頁 reload 會自動重試（TTL 9 min）
                  </div>
                </details>
                """
            st.markdown(_a1_html_m, unsafe_allow_html=True)
        except Exception:
            pass
else:
    # ===== [改动4] 手机端顶部导航 =====
    if not st.session_state.current_view:
        st.markdown("### 📊 港股 SMA 矩陣")
        
        col1, col2 = st.columns([3, 1])
        with col1:
            new_date = st.date_input("基準日期", value=st.session_state.ref_date, label_visibility="collapsed")
        with col2:
            if new_date != st.session_state.ref_date:
                st.session_state.ref_date = new_date
                st.rerun()
        
        search_input = st.text_input("🔍 股票代號", placeholder="例: 700", key="search_bar_mobile")
        if search_input:
            cleaned = clean_ticker_input(search_input)
            if cleaned: 
                st.session_state.current_view = cleaned
                st.rerun()
        
        col1, col2 = st.columns(2)
        with col1:
            sma1 = st.number_input("SMA 1", value=20, label_visibility="collapsed")
        with col2:
            sma2 = st.number_input("SMA 2", value=50, label_visibility="collapsed")
    else:
        sma1 = 20
        sma2 = 50

watchlist_data = get_watchlist_from_db()
watchlist_list = list(watchlist_data.keys()) if watchlist_data else []

# 原生 HTML form query params 導航（同行保證）
try:
    _qp_m = st.query_params.to_dict() if hasattr(st, "query_params") else {}
except Exception:
    _qp_m = {}
if _qp_m:
    _a = _qp_m.get("wl_action")
    _t = _qp_m.get("wl_ticker")
    _section_m = _qp_m.get("wl_section")
    _signal_id_m = _qp_m.get("signal_id")
    if isinstance(_a, list): _a = _a[0] if _a else ""
    if isinstance(_t, list): _t = _t[0] if _t else ""
    if isinstance(_section_m, list): _section_m = _section_m[0] if _section_m else ""
    if isinstance(_signal_id_m, list): _signal_id_m = _signal_id_m[0] if _signal_id_m else ""
    _a = str(_a or "").strip(); _t = str(_t or "").strip()
    _section_m = str(_section_m or "").strip()
    _signal_id_m = str(_signal_id_m or "").strip().upper()
    if _t and _a in ("nav", "del", "signal_reset"):
        try:
            st.query_params.clear()
        except Exception:
            pass
        if _a == "nav":
            st.session_state.current_view = _t
            if _section_m == "data":
                st.session_state.pending_scroll_target_m = "stock-data"
            st.rerun()
        elif _a == "del":
            if remove_stock_from_db(_t):
                st.rerun()
        elif _a == "signal_reset" and _signal_id_m:
            _suppressed_m = dict(st.session_state.get("trigger_signal_suppressed", {}) or {})
            _suppressed_m[f"{_signal_id_m}|{str(_t).strip().upper()}"] = True
            st.session_state.trigger_signal_suppressed = _suppressed_m
            st.rerun()

current_code = _ss_get_safe_m("current_view", "")
try:
    _rd_m_obj = _ss_get_safe_m("ref_date", None)
    if _rd_m_obj is None:
        _rd_m_obj = _ss_guard_dt_mod_m.date.today()
        try:
            _ss_set_safe_m("ref_date", _rd_m_obj)
        except Exception:
            pass
    ref_date_str = _rd_m_obj.strftime('%Y-%m-%d')
except Exception:
    ref_date_str = _ss_guard_dt_mod_m.date.today().strftime('%Y-%m-%d')

# ===== [改动5] 总覽模式 =====
if not current_code:
    st.title("📊 港股 SMA 矩陣 - 收藏總覽")
    
    if not watchlist_list:
        st.info("👈 您的收藏清單為空，請從左側加入股票。")
    else:
        # ===== [改动5.1] 响应式按钮 =====
        buttons = [
            {"label": "🔄 刷新所有數據", "key": "refresh"},
            {"label": "🛠️ 強制更新數據", "key": "force_bang"},
            {"label": "📊 比較模式", "key": "compare", "type": "primary"},
        ]
        
        clicked = action_buttons(buttons, layout="auto")
        
        if clicked == "refresh":
            clear_williams_cache()
            st.cache_data.clear()
            st.rerun()
        elif clicked == "force_bang":
            clear_williams_cache()
            _wls_m = list(watchlist_list or [])
            try:
                st.cache_data.clear()
            except Exception:
                pass
            try:
                _a1_fetch_latest_artifact_cached_m.clear()
            except Exception:
                pass
            _bok_m, _bmsg_m = _perform_force_refresh_bang_m(
                _wls_m,
                gv7_ref=None,
                ghws_ref=None,
                a1_cached_ref=_a1_fetch_latest_artifact_cached_m,
            )
            try:
                if _bok_m:
                    st.success(_bmsg_m)
                else:
                    st.warning(_bmsg_m)
            except Exception:
                pass
            st.rerun()
        elif clicked == "compare":
            st.info("📊 比較模式功能開發中...")
        
        st.divider()

        # ===== [改动5.2] 卡片式显示（A1 升級：優先讀 SQLite artifact 快取；4 線程並行抓；30 分鐘 cache；進度條避免卡頓假象） =====
        _ref_date_m = st.session_state.ref_date.strftime('%Y-%m-%d')
        _total_m = len(watchlist_list)
        _CHUNK_M = 12

        @st.cache_data(ttl=1800, show_spinner=False)
        def _load_watchlist_row_cached_m(ticker_sym: str, ref_d: str):
            """單隻收藏股：快取 30 分鐘，返回卡片所需所有輕量數據（curr_p/prev_close/chg/pct/sma_vals）或 error"""
            import concurrent.futures as _futures_m
            _yt = get_yahoo_ticker(ticker_sym)
            _df_w, _sb_w, _is_cached_w = None, None, False
            _err_msg = ""
            _s_w = _time_mod.time()

            def _inner_load():
                df_l, sb_l, cached_l = None, None, False
                try:
                    _r_l = get_data_v7(_yt, ref_d)
                    if isinstance(_r_l, tuple) and len(_r_l) >= 3:
                        df_l, sb_l, cached_l = _r_l[0], _r_l[1], _r_l[2]
                    elif isinstance(_r_l, tuple):
                        df_l, sb_l = _r_l[0], _r_l[1]
                        cached_l = False
                    else:
                        df_l = _r_l
                        cached_l = False
                except Exception as _e_l:
                    df_l = None
                    try:
                        df_l = yf.download(_yt, period="1y", progress=False, auto_adjust=False)
                        if isinstance(df_l.columns, pd.MultiIndex):
                            df_l.columns = df_l.columns.get_level_values(0)
                        end_dt = pd.to_datetime(ref_d)
                        df_l = df_l[df_l.index <= end_dt]
                    except Exception:
                        df_l = None
                return df_l, sb_l, cached_l

            try:
                with _futures_m.ThreadPoolExecutor(max_workers=1) as _ex_l:
                    _fut = _ex_l.submit(_inner_load)
                    # ☢️ 卡死修復 6：總覽並行 ThreadPoolExecutor 每隻 ticker 原 timeout=12s → 砍到 8s，
                    # 避免 20 隻 × 12s = 240s 前端 spinner 空轉 = 全黑「加載中」Stop 恆亮（使用者直覺卡死）。
                    # 8s 內 SQLite cache-hit 99% 可回 (<0.5s)；Yahoo live 8s 不到直接跳過降級串行再抓。
                    _df_w, _sb_w, _is_cached_w = _fut.result(timeout=8)
            except Exception as _e_to:
                _df_w, _sb_w, _is_cached_w = None, None, False
                _err_msg = f"{type(_e_to).__name__}: {str(_e_to)[:80]}"
            out = {
                "ticker": ticker_sym,
                "df": _df_w,
                "sb": _sb_w,
                "is_cached": bool(_is_cached_w),
                "err": _err_msg,
                "elapsed": _time_mod.time() - _s_w,
            }
            # 真實 live 請求（非 SQLite cache）才做 <100ms 短節流，避免被 429 也不卡總覽
            if (not out["is_cached"]) and (out["elapsed"] < 1.5) and (out["err"] == ""):
                _time_mod.sleep(_rand_mod.uniform(0.04, 0.12))
            return out

        # Step A：先批次並行加載所有 ticker 的數據輕量表（4 線程），最多 CHUNK=12 一批避免 iOS 卡
        _rows_payload_m: list = []
        _all_done_m = False
        try:
            import concurrent.futures as _cf_m
            _max_workers_m = 4 if _total_m >= 8 else 2 if _total_m >= 3 else 1
            with st.status(f"📡 加載收藏總覽（並行 {_max_workers_m} 線程，共 {_total_m} 支）…", expanded=False) as _stt_m:
                _prog = st.progress(0.0, text=f"0/{_total_m}")
                for _batch_start in range(0, _total_m, _CHUNK_M):
                    _batch = watchlist_list[_batch_start:_batch_start + _CHUNK_M]
                    _batch_results: dict = {}
                    with _cf_m.ThreadPoolExecutor(max_workers=_max_workers_m) as _pool_m:
                        _fut_to_tk = {_pool_m.submit(_load_watchlist_row_cached_m, tk, _ref_date_m): tk for tk in _batch}
                        _done_count = 0
                        for _f in _cf_m.as_completed(_fut_to_tk):
                            tk = _fut_to_tk[_f]
                            try:
                                # ☢️ 卡死修復 6-2：並行總覽 as_completed 再補一層 10s 硬門檻（避免 _load_watchlist 內部 ThreadPool timeout 沒被觸發時整批卡死）
                                _batch_results[tk] = _f.result(timeout=10)
                            except Exception as _e_f:
                                _batch_results[tk] = {
                                    "ticker": tk, "df": None, "sb": None, "is_cached": False,
                                    "err": f"{type(_e_f).__name__}: {str(_e_f)[:80]}", "elapsed": 0.0,
                                }
                            _done_count += 1
                            _total_done = min(_batch_start + _done_count, _total_m)
                            _prog.progress(
                                _total_done / max(_total_m, 1),
                                text=f"{_total_done}/{_total_m} · 正在處理 {tk.upper()}",
                            )
                    # 批次結果按原 watchlist order 塞回
                    for tk in _batch:
                        _rows_payload_m.append(_batch_results.get(tk))
                _stt_m.update(state="complete", label=f"✅ 加載完成（{len([r for r in _rows_payload_m if r and r.get('df') is not None])}/{_total_m} 支有數據）", expanded=False)
                _prog.empty()
            _all_done_m = True
        except Exception as _e_ppl:
            _rows_payload_m = [None] * _total_m
            try:
                st.toast(f"總覽並行加載異常（改串行降級）：{type(_e_ppl).__name__}", icon="⚠️")
            except Exception:
                pass

        # Shared Avg overview. Ttor/Tamp use exactly t-14..t-1, never t.
        _hourly_results_m = get_williams_hourly_batch(
            [p["ticker"] for p in _rows_payload_m if p and isinstance(p.get("df"), pd.DataFrame)],
            _ref_date_m,
        )
        _avg_overview_rows_m = []
        if _all_done_m:
            for _payload_m in _rows_payload_m:
                try:
                    if not _payload_m or not isinstance(_payload_m.get("df"), pd.DataFrame):
                        continue
                    _df_avg_m = _payload_m["df"].copy()
                    if isinstance(_df_avg_m.columns, pd.MultiIndex):
                        _df_avg_m.columns = _df_avg_m.columns.get_level_values(0)
                    _df_avg_m.index = pd.to_datetime(_df_avg_m.index, errors="coerce")
                    _df_avg_m = _df_avg_m.loc[
                        _df_avg_m.index.notna()
                        & (_df_avg_m.index <= pd.to_datetime(_ref_date_m))
                    ].sort_index()
                    _df_avg_m["AMP"] = compute_safe_amplitude(_df_avg_m)
                    _sb_avg_m = _payload_m.get("sb")
                    if _sb_avg_m is not None:
                        _df_avg_m, _, _ = apply_turnover_rate(_df_avg_m, _sb_avg_m)
                    _avg_overview_rows_m.append(
                        calculate_avg_overview_metrics(
                            _df_avg_m,
                            _payload_m.get("ticker"),
                            ref_date=_ref_date_m,
                            hourly_data=_hourly_results_m.get(_payload_m.get("ticker"), (None, ""))[0],
                            pb_value=(
                                (watchlist_data.get(_payload_m.get("ticker"), {}) or {}).get("buy_point_pb")
                            ),
                        )
                    )
                except Exception:
                    continue

        _hourly_missing_m = {code: source for code, (frame, source) in _hourly_results_m.items() if frame.empty}
        for _row_m in _avg_overview_rows_m:
            if not _row_m.get("_williams_hourly_ready", False):
                _code_m = _row_m["Code"]
                _hourly_missing_m.setdefault(_code_m, "最近 28 個 Williams 小時值不足")
        if _hourly_missing_m:
            with st.expander("⚠️ 部分收藏股缺少小時 Williams 數據（TS3/8/9 可能無法判定）"):
                for _code_m, _reason_m in _hourly_missing_m.items():
                    st.caption(f"{_code_m}：{_reason_m}")
        render_trigger_signal_list(st, _avg_overview_rows_m)
        render_avg_overview_table(st, _avg_overview_rows_m, key="avg_overview_mobile")
        if _avg_overview_rows_m:
            st.caption("Ttor / Tamp 使用前 14 個交易日總和，不包含基準日。")
            st.divider()

        # Step B：串行渲染卡片（HTML DOM 必須主線程；若 Step A 失敗，串行降級也能正常出卡）
        _prev_ok_m = False
        for _idx_m in range(_total_m):
            ticker = watchlist_list[_idx_m]
            if _all_done_m and _idx_m < len(_rows_payload_m) and _rows_payload_m[_idx_m] is not None:
                _payload = _rows_payload_m[_idx_m]
                df_w = _payload.get("df")
                sb_w = _payload.get("sb")
                is_cached_w = bool(_payload.get("is_cached"))
            else:
                _load_res = _load_watchlist_row_cached_m(ticker, _ref_date_m)
                df_w = _load_res.get("df")
                sb_w = _load_res.get("sb")
                is_cached_w = bool(_load_res.get("is_cached"))
                _err_payload = _load_res.get("err") or ""

            # ☢️ 總覽空白修復 1：移除舊「df None/不足 20 列直接 continue」= 全失敗時完全空白 + 0 報錯
            # 改為：失敗一律渲染對應卡片（錯誤=粉紅/不足=黃），使用者至少知道哪支壞掉+為什麼
            _is_error = (df_w is None)
            _is_short = (not _is_error) and (isinstance(df_w, pd.DataFrame) and len(df_w) <= 20)
            if _is_error or _is_short:
                with st.container():
                    col1, col2 = st.columns([2, 1])
                    with col1:
                        st.markdown(f"""
                        <div style="font-size: 18px; font-weight: bold;">
                            {ticker.upper()}
                        </div>
                        """, unsafe_allow_html=True)
                        if _is_error:
                            _dsp_err = str(_err_payload or (sb_w if isinstance(sb_w, (str, bytes)) else "")).strip() or "Timeout 8s/10s 下載失敗"
                            if len(_dsp_err) > 70: _dsp_err = _dsp_err[:70] + "…"
                            st.caption(f"❌ 加載失敗: {_dsp_err}")
                            try:
                                st.error("⚠️ Yahoo 401/網路不穩：已優先切換 騰訊/東方財富 CDN（P0/P0.5），請按下方按鈕重試")
                            except Exception:
                                pass
                        else:
                            st.caption(f"⚠️ 數據不足: 僅 {len(df_w) if df_w is not None else 0} 列（需 ≥20 列才可計算 SMA 矩陣）")
                    with col2:
                        st.markdown(f"""
                        <div style="text-align: right; font-weight: bold; color: {'#d9534f' if _is_error else '#cc8800'};">
                            {'❌ 失敗' if _is_error else '⚠️ 不足'}<br/>
                            {'按下方→進入' if _is_error else ''}
                        </div>
                        """, unsafe_allow_html=True)
                    cbtn1, cbtn2 = st.columns(2)
                    with cbtn1:
                        if st.button(f"📂 進入 {ticker.upper()} 重試", use_container_width=True, key=f"wl_nav_{ticker}_{_idx_m}"):
                            st.session_state.current_view = ticker
                            st.rerun()
                    with cbtn2:
                        if st.button("🔄 單支重試", use_container_width=True, key=f"wl_retry_{ticker}_{_idx_m}"):
                            try:
                                _load_watchlist_row_cached_m.clear(ticker, _ref_date_m)
                            except Exception:
                                try:
                                    st.cache_data.clear()
                                except Exception:
                                    pass
                            st.rerun()
                    st.divider()
                continue
            try:
                if isinstance(df_w.columns, pd.MultiIndex):
                    df_w.columns = df_w.columns.get_level_values(0)
                end_dt = pd.to_datetime(st.session_state.ref_date)
                df_w = df_w[df_w.index <= end_dt]

                curr_p_s = pd.to_numeric(df_w['Close'], errors='coerce').replace(0, np.nan).dropna()
                if len(curr_p_s) == 0:
                    raise RuntimeError("close all nan/0")
                curr_p = float(curr_p_s.iloc[-1])
                prev_close_w = curr_p_s.shift(1)
                prev_close_last = float(prev_close_w.iloc[-1]) if pd.notna(prev_close_w.iloc[-1]) else 0.0
                chg = (curr_p - prev_close_last) if prev_close_last else 0.0
                pct = (chg / prev_close_last * 100) if prev_close_last else 0.0
                _d17_series_m = calculate_d17_series(curr_p_s)
                _d17_m = float(_d17_series_m.iloc[-1]) if len(_d17_series_m) and pd.notna(_d17_series_m.iloc[-1]) else float("nan")
                _d17_trigger_m = is_d17_triggered(_d17_m)

                if is_mobile:
                    # ===== [改动5.3] 手机卡片UI =====
                    with st.container():
                        col1, col2 = st.columns([2, 1])
                        with col1:
                            _code_style_m = (
                                "font-size:18px;font-weight:bold;background:#fde047;color:#991b1b;"
                                "border:1px solid #eab308;border-radius:6px;padding:4px 8px;display:inline-block;"
                                if _d17_trigger_m else "font-size:18px;font-weight:bold;"
                            )
                            st.markdown(f"""
                            <div style="{_code_style_m}">
                                {ticker.upper()}
                            </div>
                            """, unsafe_allow_html=True)
                            st.caption(f"Price: {curr_p:.2f}")
                            if _d17_trigger_m:
                                st.caption(f"⚠️ D17: {_d17_m:+.2f}%")

                        with col2:
                            chg_color = "🟢" if chg > 0 else "🔴" if chg < 0 else "⚪"
                            color_text = "green" if chg > 0 else "red" if chg < 0 else "gray"
                            st.markdown(f"""
                            <div style="text-align: right; font-weight: bold; color: {color_text};">
                                {chg_color}<br/>{pct:+.2f}%
                            </div>
                            """, unsafe_allow_html=True)

                        with st.expander(f"📊 詳細數據", expanded=False):
                            intervals = [7, 14, 28, 57, 106, 212]
                            avgp_vals = [curr_p]
                            for p in intervals:
                                avgp_vals.append(curr_p_s.rolling(p).mean().iloc[-1] if len(curr_p_s)>=p else 0)

                            valid_avgp = [v for v in avgp_vals if v > 0]
                            avg_avgp = sum(valid_avgp) / len(valid_avgp) if valid_avgp else 0
                            avgp_mr_vals = [((v / avg_avgp) - 1)*100 if avg_avgp else 0 for v in avgp_vals]

                            st.write("**SMA 價格**")
                            col1, col2, col3 = st.columns(3)
                            with col1:
                                st.metric("SMA7", f"{avgp_vals[1]:.2f}")
                            with col2:
                                st.metric("SMA14", f"{avgp_vals[2]:.2f}")
                            with col3:
                                st.metric("SMA28", f"{avgp_vals[3]:.2f}")

                            st.write("**MR 偏差%**")
                            col1, col2, col3 = st.columns(3)
                            with col1:
                                st.metric("MR7", f"{avgp_mr_vals[1]:.2f}%")
                            with col2:
                                st.metric("MR14", f"{avgp_mr_vals[2]:.2f}%")
                            with col3:
                                st.metric("MR28", f"{avgp_mr_vals[3]:.2f}%")

                        st.divider()
                else:
                    st.write(f"**{ticker}** | Price: {curr_p:.2f} | Change: {pct:+.2f}%")
                    st.divider()
                _prev_ok_m = True
            except Exception as e:
                st.error(f"Error {ticker}: {type(e).__name__}: {str(e)[:80]}")

        # ☢️ 總覽空白修復 2：全部 0 支成功時噴醒目紅框，不再完全空白（對應你截圖 1）
        if not _prev_ok_m:
            _fail_n = _total_m
            st.error(
                f"📉 收藏總覽 {_fail_n} 支全數加載失敗（無任何成功數據）。\n"
                "👉 建議：先按最上方工具列「🛠️ 強制更新數據（防呆）」→ 不行再按「只清 RAM 快取」→ 不行按「🔄 刷新所有數據」\n"
                "👉 也可直接點選上方任一支「📂 進入代碼 重試」按鈕進入單股頁面重試（新 Build 已加上 騰訊/東方財富 CDN P0/P0.5 備援）"
            )

# ===== [改动6] 詳細模式 =====
else:
    yahoo_ticker = get_yahoo_ticker(current_code)
    display_ticker = current_code.zfill(5)
    
    # ===== [改动6.1] 手机版头部栏 =====
    if is_mobile:
        col1, col2, col3 = st.columns([1, 2, 1])
        with col1:
            if st.button("◀", use_container_width=True, key="mobile_back"):
                st.session_state.current_view = ""
                st.rerun()
            if st.button("🔄", use_container_width=True, key="mobile_soft_refresh"):
                clear_williams_cache()
                try:
                    st.cache_data.clear()
                except Exception:
                    pass
                st.rerun()
        with col2:
            st.markdown(f"<h3 style='text-align: center; margin: 0;'>{display_ticker}</h3>", unsafe_allow_html=True)
        with col3:
            is_in_watchlist = current_code in watchlist_list
            btn_label = "★ 已收藏" if is_in_watchlist else "☆ 加入"
            if st.button(btn_label, use_container_width=True, key="mobile_fav"):
                if is_in_watchlist:
                    action_ok = remove_stock_from_db(current_code)
                else:
                    action_ok = update_stock_in_db(current_code)
                if action_ok:
                    st.rerun()
            if st.button("🛠️", use_container_width=True, key="mobile_force_bang"):
                clear_williams_cache()
                _wl_m_this = [current_code]
                try:
                    st.cache_data.clear()
                except Exception:
                    pass
                try:
                    _a1_fetch_latest_artifact_cached_m.clear()
                except Exception:
                    pass
                _bok_mt, _bmsg_mt = _perform_force_refresh_bang_m(
                    _wl_m_this,
                    gv7_ref=None,
                    ghws_ref=None,
                    a1_cached_ref=_a1_fetch_latest_artifact_cached_m,
                )
                try:
                    if _bok_mt:
                        st.success(_bmsg_mt)
                    else:
                        st.warning(_bmsg_mt)
                except Exception:
                    pass
                st.rerun()
    else:
        # 桌面版头部
        col_t, col_b = st.columns([0.85, 0.15])
        with col_t: 
            st.title(f"📊 {display_ticker}")
        with col_b:
            st.write("")
            is_in_watchlist = current_code in watchlist_list
            if is_in_watchlist:
                if st.button("★ 已收藏", type="primary", use_container_width=True, key="stock_d_wl"):
                    if remove_stock_from_db(current_code):
                        st.rerun()
            else:
                if st.button("☆ 加入", use_container_width=True, key="stock_d_wl"):
                    if update_stock_in_db(current_code):
                        st.rerun()
            if st.button("🛠️ 強制更新此股", use_container_width=True, key="stock_d_force"):
                clear_williams_cache()
                _wl_mt2 = [current_code]
                try:
                    st.cache_data.clear()
                except Exception:
                    pass
                try:
                    _a1_fetch_latest_artifact_cached_m.clear()
                except Exception:
                    pass
                _bok_mt2, _bmsg_mt2 = _perform_force_refresh_bang_m(
                    _wl_mt2,
                    gv7_ref=None,
                    ghws_ref=None,
                    a1_cached_ref=_a1_fetch_latest_artifact_cached_m,
                )
                try:
                    if _bok_mt2:
                        st.success(_bmsg_mt2)
                    else:
                        st.warning(_bmsg_mt2)
                except Exception:
                    pass
                st.rerun()
            if st.button("🔄 刷新", use_container_width=True, key="stock_d_refresh"):
                clear_williams_cache()
                try:
                    st.cache_data.clear()
                except Exception:
                    pass
                st.rerun()
    
    _YF_LAST_ERROR_M: Dict[str, Any] = {}
    _NATIVE_DL_STATS_M = {"native_attempts": 0, "native_success": 0, "yf_attempts": 0, "yf_success": 0}
    _YF_PERR_LOG_M = []
    _YF_STEP_LOG_M = []
    _YF_LOG_LOCK_M = _YF_SESS_MGR_M._lock if hasattr(_YF_SESS_MGR_M, "_lock") else None

    def _yf_append_log_m(log_list, payload, limit=20):
        try:
            if _YF_LOG_LOCK_M: _YF_LOG_LOCK_M.acquire(timeout=0.5)
            log_list.append(payload)
            while len(log_list) > limit: log_list.pop(0)
        except Exception:
            pass
        finally:
            try:
                if _YF_LOG_LOCK_M and _YF_LOG_LOCK_M.locked(): _YF_LOG_LOCK_M.release()
            except Exception:
                pass

    def _yf_log_step_m(symbol, stage, msg):
        _yf_append_log_m(_YF_STEP_LOG_M,
                         (_time_mod.strftime("%H:%M:%S"), symbol, stage, (msg or "")[:220]), limit=12)

    def _should_force_live_by_clock_m(last_trade_date):
        try:
            import zoneinfo as _zi_m
        except Exception:
            from backports import zoneinfo as _zi_m  # type: ignore
        try:
            _hkt_m = _zi_m.ZoneInfo("Asia/Hong_Kong")
        except Exception:
            try:
                _hkt_m = _zi_m.ZoneInfo("Hongkong")
            except Exception:
                _hkt_m = None
        _now_m = pd.Timestamp.now(tz=_hkt_m or "Asia/Hong_Kong")
        _today_m = _now_m.date()
        _delta_m = (_today_m - pd.to_datetime(last_trade_date).date()).days
        _dow_m = _now_m.weekday()
        _is_weekday_m = _dow_m < 5
        _h_m, _mi_m = _now_m.hour, _now_m.minute
        _post_close_m = (_h_m > 17) or (_h_m == 17 and _mi_m >= 30)
        if _is_weekday_m and _post_close_m:
            return _delta_m >= 1
        return _delta_m >= 2

    def _persist_lerr_m(symbol: str, route: str, detail: str):
        try:
            _YF_LAST_ERROR_M[symbol] = {
                "time": _time_mod.strftime("%H:%M:%S"),
                "route": route,
                "detail": (detail or "")[:240],
            }
        except Exception:
            pass
        _yf_append_log_m(_YF_PERR_LOG_M,
                         (_time_mod.strftime("%H:%M:%S"), symbol, route, (detail or "")[:240]), limit=80)

    def _native_yahoo_chart_download_m(symbol, range_: str = "3y", interval: str = "1d", timeout: int = 25):
        from urllib.parse import urlencode as _urlenc_m
        uas_m = [
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Mobile/15E148 Safari/604.1",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Safari/605.1.15",
            "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Mobile Safari/537.36",
        ]
        ua_m = _rand_mod.choice(uas_m)
        _yf_log_step_m(symbol, "native.init", f"ua={ua_m[:40]}... range={range_}")
        hdrs_m = {
            "User-Agent": ua_m,
            "Accept": "application/json,text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "zh-TW,zh-Hant;q=0.9,zh;q=0.8,en-US;q=0.7,en;q=0.6",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
            "Referer": f"https://finance.yahoo.com/quote/{symbol}",
        }
        with requests.Session() as s_m:
            s_m.headers.update(hdrs_m)
            last_err_m = None
            try:
                _time_mod.sleep(_rand_mod.uniform(0.6, 1.4))
                _yf_log_step_m(symbol, "native.warmup1", "GET finance.yahoo.com/")
                r = s_m.get("https://finance.yahoo.com/", timeout=min(timeout, 15), allow_redirects=True)
                _yf_log_step_m(symbol, "native.warmup1", f"status={r.status_code} len={len(r.content or b'')}")
            except Exception as e:
                _yf_log_step_m(symbol, "native.warmup1", f"EXCEPTION {type(e).__name__}: {str(e)[:120]}")
                last_err_m = RuntimeError(f"warmup failed: {type(e).__name__}")
            try:
                _yf_log_step_m(symbol, "native.warmup2", "GET consent.yahoo.com")
                s_m.get("https://consent.yahoo.com/v2/collectConsent?sessionId=3_cc-session_" + str(int(_time_mod.time()*1000)),
                        timeout=min(timeout, 10), allow_redirects=True)
            except Exception as e_w:
                _yf_log_step_m(symbol, "native.warmup2", f"EXCEPTION {type(e_w).__name__}")

            _time_mod.sleep(_rand_mod.uniform(0.8, 1.6))

            p_basic_m = {"range": range_, "interval": interval,
                         "includeAdjustedClose": "false", "includePrePost": "false"}
            p_ev_m = {**p_basic_m, "events": "div%2Csplits%2CcapitalGains"}
            def make_m(host):
                return [
                    f"https://{host}/v8/finance/chart/{symbol}?{_urlenc_m(p_ev_m)}",
                    f"https://{host}/v8/finance/chart/{symbol}?{_urlenc_m(p_basic_m)}",
                ]
            urls_m = (make_m("query1.finance.yahoo.com") +
                      make_m("query2.finance.yahoo.com"))
            _yf_log_step_m(symbol, "native.urls", f"count={len(urls_m)} first={urls_m[0].split('?')[0]}")
            for i, u in enumerate(urls_m):
                try:
                    _time_mod.sleep(_rand_mod.uniform(1.2, 2.8))
                    _yf_log_step_m(symbol, f"native.req[{i}]", f"GET {u.split('//')[1].split('?')[0]}")
                    r_m = s_m.get(u, timeout=timeout, allow_redirects=True)
                    body_len = len(r_m.content or b"")
                    snip = ""
                    try: snip = (r_m.text or "")[:160]
                    except Exception: pass
                    _yf_log_step_m(symbol, f"native.req[{i}]", f"status={r_m.status_code} len={body_len} snip={snip}")
                    if r_m.status_code != 200:
                        last_err_m = RuntimeError(f"HTTP {r_m.status_code} @ {u.split('//')[1].split('?')[0][:36]} | {snip}")
                        _persist_lerr_m(symbol, f"native[{i}]", str(last_err_m))
                        continue
                    try:
                        d_m = r_m.json()
                    except Exception as je:
                        last_err_m = RuntimeError(f"JSON parse: {je} | head={snip}")
                        _persist_lerr_m(symbol, f"native[{i}]", str(last_err_m))
                        continue
                    res_l = d_m.get("chart", {}).get("result") or []
                    if not res_l:
                        err = (d_m.get("chart", {}).get("error") or {})
                        last_err_m = RuntimeError(f"empty result: code={err.get('code')} desc={str(err.get('description',''))[:100]}")
                        _persist_lerr_m(symbol, f"native[{i}]", str(last_err_m))
                        continue
                    res = res_l[0]
                    meta = res.get("meta") or {}
                    _yf_log_step_m(symbol, f"native.req[{i}]",
                                   f"meta symbol={meta.get('symbol')} currency={meta.get('currency')} ts_len={len(res.get('timestamp') or [])}")
                    ts_m = res.get("timestamp") or []
                    q_m = (res.get("indicators") or {}).get("quote") or []
                    if not ts_m or not q_m:
                        last_err_m = RuntimeError("missing ts/quote")
                        _persist_lerr_m(symbol, f"native[{i}]", str(last_err_m))
                        continue
                    q0 = q_m[0]
                    idx = pd.to_datetime(ts_m, unit="s", utc=True).tz_convert(None)
                    o_m = q0.get("open") or []
                    h_m = q0.get("high") or []
                    l_m = q0.get("low") or []
                    c_m = q0.get("close") or []
                    v_m = q0.get("volume") or []
                    n_m = min(len(idx), len(o_m), len(h_m), len(l_m), len(c_m), len(v_m))
                    if n_m < 10:
                        last_err_m = RuntimeError(f"rows too few ({n_m})")
                        _persist_lerr_m(symbol, f"native[{i}]", str(last_err_m))
                        continue
                    df_m = pd.DataFrame({
                        "Open": o_m[:n_m], "High": h_m[:n_m], "Low": l_m[:n_m],
                        "Close": c_m[:n_m], "Volume": v_m[:n_m],
                    }, index=idx[:n_m])
                    _yf_log_step_m(symbol, f"native.req[{i}]",
                                   f"SUCCESS rows={len(df_m)} close_last={df_m['Close'].iloc[-1] if len(df_m) else '?'}")
                    return df_m, None
                except Exception as e_ex:
                    last_err_m = RuntimeError(f"{type(e_ex).__name__}: {str(e_ex)[:180]}")
                    _persist_lerr_m(symbol, f"native[{i}]", str(last_err_m))
                    _yf_log_step_m(symbol, f"native.req[{i}]", f"EXCEPTION {type(e_ex).__name__}: {str(e_ex)[:140]}")
                    continue
        raise RuntimeError(f"native yahoo chart failed: {last_err_m}")

    def _native_stooq_download_m(symbol: str, period_years: int = 5, timeout: int = 25):
        from io import StringIO
        from datetime import datetime, timedelta
        _yf_log_step_m(symbol, "stooq.init", f"period={period_years}y symbol={symbol}")
        try:
            stooq_sym = symbol
            to_d = datetime.now()
            from_d = to_d - timedelta(days=int(period_years * 365.25) + 20)
            d1, m1, y1 = str(from_d.day).zfill(2), str(from_d.month).zfill(2), str(from_d.year)
            d2, m2, y2 = str(to_d.day).zfill(2), str(to_d.month).zfill(2), str(to_d.year)
            uas_s = [
                "Mozilla/5.0 (iPhone; CPU iPhone OS 17_6 like Mac OS X) AppleWebKit/605.1.15",
                "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0",
            ]
            hdrs_s = {
                "User-Agent": _rand_mod.choice(uas_s),
                "Accept": "text/csv,text/html,*/*;q=0.6",
                "Accept-Language": "en-US,en;q=0.9,zh-TW;q=0.7",
            }
            urls_s = [
                f"https://stooq.com/q/d/l/?s={stooq_sym}&d1={y1}{m1}{d1}&d2={y2}{m2}{d2}&i=d",
                f"https://stooq.pl/q/d/l/?s={stooq_sym}&d1={y1}{m1}{d1}&d2={y2}{m2}{d2}&i=d",
            ]
            _yf_log_step_m(symbol, "stooq.urls", f"count={len(urls_s)} first_s={stooq_sym}")
            last_err = None
            for idx, url in enumerate(urls_s):
                try:
                    _time_mod.sleep(_rand_mod.uniform(0.3, 0.8))
                    _yf_log_step_m(symbol, f"stooq.req[{idx}]", f"GET {url.split('//')[1].split('&')[0]}")
                    r = requests.get(url, headers=hdrs_s, timeout=timeout, allow_redirects=True)
                    body = r.text or ""
                    _yf_log_step_m(symbol, f"stooq.req[{idx}]", f"status={r.status_code} len={len(body)} snip={body[:120]}")
                    if r.status_code != 200 or "Date,Open,High,Low,Close,Volume" not in body:
                        last_err = RuntimeError(f"Stooq[{idx}] invalid resp status={r.status_code} | head={body[:100]}")
                        _persist_lerr_m(symbol, f"stooq[{idx}]", str(last_err))
                        continue
                    try:
                        df = pd.read_csv(StringIO(body), parse_dates=["Date"])
                    except Exception as pe:
                        last_err = RuntimeError(f"Stooq[{idx}] csv parse failed: {pe}")
                        _persist_lerr_m(symbol, f"stooq[{idx}]", str(last_err))
                        continue
                    if len(df) < 20 or "Close" not in df.columns:
                        last_err = RuntimeError(f"Stooq[{idx}] rows too few ({len(df)}) or no Close")
                        _persist_lerr_m(symbol, f"stooq[{idx}]", str(last_err))
                        continue
                    df = df.set_index("Date").sort_index()
                    df.index = pd.to_datetime(df.index)
                    df.columns = [c if c in ("Open","High","Low","Close","Volume") else c.capitalize() for c in df.columns]
                    for col in ("Open","High","Low","Close","Volume"):
                        if col not in df.columns: df[col] = np.nan
                    df = df[["Open","High","Low","Close","Volume"]].dropna(subset=["Close"])
                    if len(df) < 20:
                        last_err = RuntimeError(f"Stooq[{idx}] after dropna rows too few ({len(df)})")
                        _persist_lerr_m(symbol, f"stooq[{idx}]", str(last_err))
                        continue
                    _yf_log_step_m(symbol, f"stooq.req[{idx}]", f"SUCCESS rows={len(df)} close_last={float(df['Close'].iloc[-1])}")
                    return df, None
                except Exception as e:
                    last_err = RuntimeError(f"Stooq[{idx}] {type(e).__name__}: {str(e)[:160]}")
                    _persist_lerr_m(symbol, f"stooq[{idx}]", str(last_err))
                    _yf_log_step_m(symbol, f"stooq.req[{idx}]", f"EXCEPTION {type(e).__name__}: {str(e)[:120]}")
                    continue
            raise RuntimeError(f"Stooq all failed: {last_err}")
        except Exception as e_out:
            raise RuntimeError(f"Stooq outer: {type(e_out).__name__}: {str(e_out)[:160]}") from e_out

    def _try_yfinance_download_m(symbol, period: str = "3y", timeout: int = 30):
        try:
            sess_m = _YF_SESS_MGR_M.get_session()
            if sess_m is not None:
                try:
                    yf_sg = getattr(yf, "_get_session", None)
                    if callable(yf_sg):
                        yf_cur = yf_sg()
                        if yf_cur is not None:
                            for k, v in sess_m.headers.items():
                                try: yf_cur.headers[k] = v
                                except Exception: continue
                except Exception:
                    pass
            try:
                _persist_lerr_m(symbol, "yfinance", f"Ticker.history period={period} repair=False")
                t = yf.Ticker(symbol)
                df = t.history(period=period, auto_adjust=False, actions=False,
                               repair=False, timeout=timeout)
            except Exception:
                _persist_lerr_m(symbol, "yfinance", f"Ticker.history failed → fallback download()")
                df = yf.download(symbol, period=period, progress=False, auto_adjust=False, timeout=timeout, actions=False)
            if df is None or df.empty:
                raise RuntimeError("yfinance returned empty DataFrame")
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            share_base = None
            try:
                t2 = yf.Ticker(symbol)
                share_base = get_turnover_share_base(t2)
            except Exception:
                share_base = None
            return df, share_base
        except Exception as exc:
            msg = str(exc) or ""
            short = f"{type(exc).__name__}: {msg[:180]}"
            _persist_lerr_m(symbol, "yfinance", short)
            raise RuntimeError(short) from exc

    def _native_sina_download_m(symbol: str, timeout: int = 25):
        import json as _json_m
        import re as _re_m
        _yf_log_step_m(symbol, "sina.init", f"symbol={symbol}")
        try:
            digits = _re_m.sub(r"\D", "", symbol)
            if not digits:
                raise RuntimeError(f"sina: symbol {symbol} 沒數字")
            pad_variants = []
            if len(digits) <= 4:
                pad_variants.append(digits.zfill(4))
                pad_variants.append(digits.zfill(5))
            elif len(digits) == 5:
                pad_variants.append(digits.zfill(5))
                pad_variants.append(digits.zfill(4))
            else:
                pad_variants.append(digits)
            pad_variants.append(digits)
            seen_hk_m = set()
            hk_codes_m = []
            for p in pad_variants:
                hk = f"hk{p}"
                if hk not in seen_hk_m:
                    seen_hk_m.add(hk); hk_codes_m.append(hk)
            hdrs = {
                "User-Agent": _rand_mod.choice([
                    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.6 Mobile/15E148 Safari/604.1",
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
                ]),
                "Accept": "application/json,text/plain,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh-TW;q=0.9,zh;q=0.8,en;q=0.7",
                "Referer": "https://finance.sina.com.cn/",
            }
            base_hosts_m = [
                "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
                "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
            ]
            urls = []
            for hk in hk_codes_m:
                for host in base_hosts_m:
                    urls.append((hk, f"{host}?symbol={hk}&scale=240&ma=no&datalen=1500"))
            _yf_log_step_m(symbol, "sina.urls", f"hk_codes={hk_codes_m} total_urls={len(urls)}")
            last_err = None
            for idx, (_hk_ref, url) in enumerate(urls):
                try:
                    _time_mod.sleep(_rand_mod.uniform(0.3, 0.9))
                    _yf_log_step_m(symbol, f"sina.req[{idx}]", f"hk={_hk_ref} GET {url.split('//')[1].split('?')[0]}")
                    r = requests.get(url, headers=hdrs, timeout=timeout, allow_redirects=True)
                    raw = (r.text or "").strip()
                    _yf_log_step_m(symbol, f"sina.req[{idx}]", f"hk={_hk_ref} status={r.status_code} len={len(raw)} snip={raw[:140]}")
                    if r.status_code != 200 or not raw:
                        last_err = RuntimeError(f"sina[{idx}] hk={_hk_ref} empty/status={r.status_code} | head={raw[:100]}")
                        _persist_lerr_m(symbol, f"sina[{idx}]", str(last_err))
                        continue
                    if raw.startswith("(") and raw.endswith(")"):
                        raw = raw[1:-1]
                    try:
                        arr = _json_m.loads(raw)
                    except Exception as je:
                        last_err = RuntimeError(f"sina[{idx}] hk={_hk_ref} JSON parse: {je} | head={raw[:120]}")
                        _persist_lerr_m(symbol, f"sina[{idx}]", str(last_err))
                        continue
                    if not isinstance(arr, list) or len(arr) < 20:
                        last_err = RuntimeError(f"sina[{idx}] hk={_hk_ref} rows too few ({len(arr) if isinstance(arr, list) else type(arr)})")
                        _persist_lerr_m(symbol, f"sina[{idx}]", str(last_err))
                        continue
                    dates, opens, highs, lows, closes, volumes = [], [], [], [], [], []
                    ok = 0
                    for item in arr:
                        if not isinstance(item, dict): continue
                        try:
                            d = item.get("day") or item.get("date") or item.get("time")
                            o = float(item.get("open") or 0)
                            h = float(item.get("high") or 0)
                            l = float(item.get("low") or 0)
                            c = float(item.get("close") or 0)
                            v = float(item.get("volume") or 0)
                            if not d or o <= 0 or c <= 0 or h <= 0 or l <= 0:
                                continue
                            dates.append(pd.to_datetime(d))
                            opens.append(o); highs.append(h); lows.append(l); closes.append(c); volumes.append(int(v))
                            ok += 1
                        except Exception:
                            continue
                    if ok < 20:
                        last_err = RuntimeError(f"sina[{idx}] valid rows too few ({ok})")
                        _persist_lerr_m(symbol, f"sina[{idx}]", str(last_err))
                        continue
                    df = pd.DataFrame({
                        "Open": opens, "High": highs, "Low": lows,
                        "Close": closes, "Volume": volumes,
                    }, index=dates).sort_index()
                    _yf_log_step_m(symbol, f"sina.req[{idx}]", f"SUCCESS rows={len(df)} close_last={float(df['Close'].iloc[-1])}")
                    return df, None
                except Exception as e:
                    last_err = RuntimeError(f"sina[{idx}] {type(e).__name__}: {str(e)[:160]}")
                    _persist_lerr_m(symbol, f"sina[{idx}]", str(last_err))
                    _yf_log_step_m(symbol, f"sina.req[{idx}]", f"EXCEPTION {type(e).__name__}: {str(e)[:120]}")
                    continue
            raise RuntimeError(f"sina all failed: {last_err}")
        except Exception as e_out:
            raise RuntimeError(f"sina outer: {type(e_out).__name__}: {str(e_out)[:160]}") from e_out

    @st.cache_data(ttl=3600, show_spinner=False)
    def get_data_v7(symbol, end_date):
        sym_upper_m = str(symbol).strip().upper()

        _force_live_m = False
        try:
            _force_live_m = _is_force_live_requested_m()
        except Exception:
            _force_live_m = False

        # Step A: prefer SQLite persistent cache (daemon pre-fetched).
        # Freshness guard: if last_trade_date > 3 calendar days before today,
        # force StepB live-fetch (avoids stale SQLite locking baseline forever).
        # User-initiated "Force Refresh Bang" also skips Step A entirely for immediate live pull.
        is_cached = False
        if (not _force_live_m) and _CACHE_LAYER_OK_M and _get_cached_ohlcv_m is not None:
            try:
                df_cache_m, sb_cache_m, cs_m = _get_cached_ohlcv_m(sym_upper_m, end_date=end_date, max_age_sec=3*60*60, bump_stats=True)
                if df_cache_m is not None and len(df_cache_m) > 10 and (cs_m in ("HIT", "STALE")):
                    use_cache = True
                    try:
                        idx = pd.to_datetime(df_cache_m.index) if not isinstance(df_cache_m.index, pd.DatetimeIndex) else df_cache_m.index
                        last_td = pd.to_datetime(idx.max()).date()
                        if _should_force_live_by_clock_m(last_td) and cs_m == "HIT":
                            use_cache = False
                    except Exception:
                        use_cache = True
                    if use_cache:
                        return df_cache_m, sb_cache_m, True
                if cs_m == "MISS" and _request_async_fetch_m is not None:
                    try:
                        _request_async_fetch_m(sym_upper_m)
                    except Exception:
                        pass
            except Exception:
                pass

        last_err = None
        if _YF_SESS_MGR_M.should_skip(symbol):
            return None, None, False

        result_df_m, result_sb_m = None, None
        source_route_m: Optional[str] = None
        for attempt in range(3):
            # --- Route 0 (P0 最優先，大陸 CDN 穩定/無 crumb): 腾讯 Tencent qt.gtimg.cn ---
            if _NATIVE_TENCENT_OK_M and _native_tencent_download_m is not None:
                _NATIVE_DL_STATS_M["tencent_attempts"] = _NATIVE_DL_STATS_M.get("tencent_attempts", 0) + 1
                try:
                    df, share_base = _native_tencent_download_m(symbol, timeout=22)
                    df = df[df.index <= pd.to_datetime(end_date)]
                    if df is not None and len(df) > 5:
                        if share_base is None or not (pd.notna(share_base) and float(share_base) > 0):
                            share_base, _ = _resolve_share_base_post_m(df, symbol)
                        _YF_SESS_MGR_M.record_success(symbol)
                        _NATIVE_DL_STATS_M["tencent_success"] = _NATIVE_DL_STATS_M.get("tencent_success", 0) + 1
                        _persist_lerr_m(symbol, "tencent", f"OK rows={len(df)}")
                        result_df_m, result_sb_m, source_route_m = df, share_base, "tencent"
                        break
                except Exception as e_tc:
                    last_err = e_tc

            # --- Route 0.5 (P0.5, 大陸次穩定): 東方財富 Eastmoney push2his ---
            if _NATIVE_EASTMONEY_OK_M and _native_eastmoney_download_m is not None:
                _NATIVE_DL_STATS_M["eastmoney_attempts"] = _NATIVE_DL_STATS_M.get("eastmoney_attempts", 0) + 1
                try:
                    df, share_base = _native_eastmoney_download_m(symbol, timeout=22)
                    df = df[df.index <= pd.to_datetime(end_date)]
                    if df is not None and len(df) > 5:
                        if share_base is None or not (pd.notna(share_base) and float(share_base) > 0):
                            share_base, _ = _resolve_share_base_post_m(df, symbol)
                        _YF_SESS_MGR_M.record_success(symbol)
                        _NATIVE_DL_STATS_M["eastmoney_success"] = _NATIVE_DL_STATS_M.get("eastmoney_success", 0) + 1
                        _persist_lerr_m(symbol, "eastmoney", f"OK rows={len(df)}")
                        result_df_m, result_sb_m, source_route_m = df, share_base, "eastmoney"
                        break
                except Exception as e_em:
                    last_err = e_em

            # --- Route 1: 原生 requests 優先 ---
            _NATIVE_DL_STATS_M["native_attempts"] = _NATIVE_DL_STATS_M.get("native_attempts", 0) + 1
            try:
                df, share_base = _native_yahoo_chart_download_m(symbol, range_="3y", interval="1d", timeout=25)
                df = df[df.index <= pd.to_datetime(end_date)]
                if df is not None and len(df) > 5:
                    if share_base is None or not (pd.notna(share_base) and float(share_base) > 0):
                        share_base, _ = _resolve_share_base_post_m(df, symbol)
                    _YF_SESS_MGR_M.record_success(symbol)
                    _NATIVE_DL_STATS_M["native_success"] = _NATIVE_DL_STATS_M.get("native_success", 0) + 1
                    _persist_lerr_m(symbol, "native", f"OK rows={len(df)}")
                    result_df_m, result_sb_m, source_route_m = df, share_base, "native"
                    break
            except Exception as e_n:
                last_err = e_n
            # --- Route 2: 原生失敗才 fallback yfinance ---
            _NATIVE_DL_STATS_M["yf_attempts"] = _NATIVE_DL_STATS_M.get("yf_attempts", 0) + 1
            try:
                df, share_base = _try_yfinance_download_m(symbol, period="3y", timeout=30)
                df = df[df.index <= pd.to_datetime(end_date)]
                if df is not None and len(df) > 5:
                    if share_base is None or not (pd.notna(share_base) and float(share_base) > 0):
                        share_base, _ = _resolve_share_base_post_m(df, symbol)
                    _YF_SESS_MGR_M.record_success(symbol)
                    _NATIVE_DL_STATS_M["yf_success"] = _NATIVE_DL_STATS_M.get("yf_success", 0) + 1
                    _persist_lerr_m(symbol, "yfinance", f"OK rows={len(df)}")
                    result_df_m, result_sb_m, source_route_m = df, share_base, "yfinance"
                    break
            except Exception as e_yf:
                last_err = e_yf

            # --- Route 3: Yahoo 雙路線全失敗 → 最終備援 Stooq CSV（完全不需要 crumb） ---
            _NATIVE_DL_STATS_M["stooq_attempts"] = _NATIVE_DL_STATS_M.get("stooq_attempts", 0) + 1
            try:
                df, share_base = _native_stooq_download_m(symbol, period_years=5, timeout=25)
                df = df[df.index <= pd.to_datetime(end_date)]
                if df is not None and len(df) > 5:
                    if share_base is None or not (pd.notna(share_base) and float(share_base) > 0):
                        share_base, _ = _resolve_share_base_post_m(df, symbol)
                    _YF_SESS_MGR_M.record_success(symbol)
                    _NATIVE_DL_STATS_M["stooq_success"] = _NATIVE_DL_STATS_M.get("stooq_success", 0) + 1
                    _persist_lerr_m(symbol, "stooq", f"OK rows={len(df)}")
                    result_df_m, result_sb_m, source_route_m = df, share_base, "stooq"
                    break
            except Exception as e_sq:
                last_err = e_sq

            # --- Route 4: Yahoo + Stooq 全失敗 → 新浪財經 HK 歷史 K 線 JSON（完全不需要 crumb） ---
            _NATIVE_DL_STATS_M["sina_attempts"] = _NATIVE_DL_STATS_M.get("sina_attempts", 0) + 1
            try:
                df, share_base = _native_sina_download_m(symbol, timeout=25)
                df = df[df.index <= pd.to_datetime(end_date)]
                if df is not None and len(df) > 5:
                    if share_base is None or not (pd.notna(share_base) and float(share_base) > 0):
                        share_base, _ = _resolve_share_base_post_m(df, symbol)
                    _YF_SESS_MGR_M.record_success(symbol)
                    _NATIVE_DL_STATS_M["sina_success"] = _NATIVE_DL_STATS_M.get("sina_success", 0) + 1
                    _persist_lerr_m(symbol, "sina", f"OK rows={len(df)}")
                    result_df_m, result_sb_m, source_route_m = df, share_base, "sina"
                    break
            except Exception as e_si:
                last_err = e_si

            msg = str(last_err) or ""
            name = type(last_err).__name__
            if attempt < 2 and ("Invalid Crumb" in msg or "Unauthorized" in msg or "RateLimit" in name
                                or "Too Many Requests" in msg or "HTTP 40" in msg or "HTTP 5" in msg
                                or "empty" in msg.lower()):
                backoff_m = (2 ** attempt) * (1.0 + _rand_mod.random())
                _time_mod.sleep(backoff_m)
                continue
            break

        if result_df_m is not None and len(result_df_m) > 10 and _CACHE_LAYER_OK_M and _upsert_ohlcv_m is not None:
            try:
                _upsert_ohlcv_m(sym_upper_m, result_df_m, share_base=result_sb_m, source=(source_route_m or "live_mobile"))
            except Exception:
                pass

        if result_df_m is None and last_err is not None:
            _YF_SESS_MGR_M.record_failure(symbol, cooldown_sec=180)
            _persist_lerr_m(symbol, "final", f"ALL 3 attempts failed | last={type(last_err).__name__}: {str(last_err)[:160]}")
            return None, None, False

        return result_df_m, result_sb_m, False

    _res_v7 = get_data_v7(yahoo_ticker, st.session_state.ref_date)
    if isinstance(_res_v7, tuple) and len(_res_v7) >= 3:
        df, share_base = _res_v7[0], _res_v7[1]
    elif isinstance(_res_v7, tuple):
        df, share_base = _res_v7[0], _res_v7[1]
    else:
        df, share_base = _res_v7, None
    
    if df is None or len(df) <= 5:
        _extra_info_m = []
        _extra_info_m.append(f"🛠️  Build: {_APP_BUILD_M.get('commit','?')}  |  yfinance: {_APP_BUILD_M.get('yf_version','?')}")
        _extra_info_m.append(f"🔎  Yahoo ticker 送出: `{yahoo_ticker}`  |  原代碼: `{current_code}`")
        try:
            until_m = _YF_SESS_MGR_M._error_until.get(yahoo_ticker, 0.0) or _YF_SESS_MGR_M._error_until.get(current_code, 0.0)
            left_m = max(0, int(until_m - _time_mod.time()))
            if left_m > 0:
                _extra_info_m.append(f"⌛ Error 降級中：{left_m}s 後自動重試（節省 Yahoo 配額）")
        except Exception:
            pass
        try:
            ec_m = _YF_SESS_MGR_M._error_count.get(yahoo_ticker, 0) or _YF_SESS_MGR_M._error_count.get(current_code, 0)
            if ec_m:
                _extra_info_m.append(f"⚠️ 連續失敗次數: {ec_m}")
        except Exception:
            pass
        try:
            lerr = _YF_LAST_ERROR_M.get(yahoo_ticker) or _YF_LAST_ERROR_M.get(current_code) or _YF_LAST_ERROR_M.get(yahoo_ticker.replace(".HK","").replace(".hk",""))
            if lerr:
                _extra_info_m.append(f"🧭 最後嘗試 [{lerr.get('route','?')}] @ {lerr.get('time','?')}：{lerr.get('detail','')}")
        except Exception:
            pass
        try:
            tc_at = _NATIVE_DL_STATS_M.get("tencent_attempts", 0)
            tc_ok = _NATIVE_DL_STATS_M.get("tencent_success", 0)
            em_at = _NATIVE_DL_STATS_M.get("eastmoney_attempts", 0)
            em_ok = _NATIVE_DL_STATS_M.get("eastmoney_success", 0)
            n_at = _NATIVE_DL_STATS_M.get("native_attempts", 0)
            n_ok = _NATIVE_DL_STATS_M.get("native_success", 0)
            y_at = _NATIVE_DL_STATS_M.get("yf_attempts", 0)
            y_ok = _NATIVE_DL_STATS_M.get("yf_success", 0)
            s_at = _NATIVE_DL_STATS_M.get("stooq_attempts", 0)
            s_ok = _NATIVE_DL_STATS_M.get("stooq_success", 0)
            si_at = _NATIVE_DL_STATS_M.get("sina_attempts", 0)
            si_ok = _NATIVE_DL_STATS_M.get("sina_success", 0)
            if (tc_at + em_at + n_at + y_at + s_at + si_at) > 0:
                _extra_info_m.append(f"📊 下載統計：tencent {tc_ok}/{tc_at}  |  eastmoney {em_ok}/{em_at}  |  native {n_ok}/{n_at}  |  yfinance {y_ok}/{y_at}  |  stooq {s_ok}/{s_at}  |  sina {si_ok}/{si_at}")
        except Exception:
            pass
        try:
            _matches_step_m = []
            for _t, _sym, _stg, _msg in reversed(_YF_STEP_LOG_M):
                if _sym == yahoo_ticker or _sym == current_code:
                    _matches_step_m.append(f"[{_t}] {_stg} → {_msg}")
                if len(_matches_step_m) >= 24: break
            if _matches_step_m:
                _extra_info_m.append("🔧 --- DEBUG STEP LOG (限前 24 條) ---")
                for _l in _matches_step_m:
                    _extra_info_m.append("🔧 " + _l)
        except Exception:
            pass
        try:
            _matches_perr_m = []
            for _t, _sym, _rt, _det in reversed(_YF_PERR_LOG_M):
                if _sym == yahoo_ticker or _sym == current_code:
                    _matches_perr_m.append(f"[{_t}] <{_rt}> {_det}")
                if len(_matches_perr_m) >= 12: break
            if _matches_perr_m:
                _extra_info_m.append("🚨 --- PERSIST ERRORS (限前 12 條) ---")
                for _l in _matches_perr_m:
                    _extra_info_m.append("🚨 " + _l)
        except Exception:
            pass
        st.error("⚠️ 載入失敗：Yahoo Finance 暫時拒絕連線（Invalid Crumb / 401 Unauthorized）。已自動切 Stooq 備援；若仍失敗請按下方按鈕重試。")
        for _l in _extra_info_m:
            st.caption(_l)
        if st.button("🔄 重試載入數據（清除 blacklist + cache）", use_container_width=True, key="mobile_retry_df"):
            for _tk in (yahoo_ticker, current_code):
                try:
                    _YF_SESS_MGR_M._error_count.pop(_tk, None)
                    _YF_SESS_MGR_M._error_until.pop(_tk, None)
                except Exception:
                    pass
            get_data_v7.clear()
            st.rerun()
    else:
        periods_sma = [7, 14, 28, 57, 106, 212]
        for p in periods_sma: 
            df[f'SMA_{p}'] = df['Close'].rolling(p).mean()
        if f'SMA_{sma1}' not in df.columns: 
            df[f'SMA_{sma1}'] = df['Close'].rolling(sma1).mean()
        if f'SMA_{sma2}' not in df.columns: 
            df[f'SMA_{sma2}'] = df['Close'].rolling(sma2).mean()
        
        df, turnover_status, turnover_reason = apply_turnover_rate(df, share_base)
        if turnover_status != TURNOVER_STATUS_CALCULATED and (share_base is None or not (pd.notna(share_base) and float(share_base) > 0)):
            try:
                approx_base, approx_note = _resolve_share_base_post_m(df, yahoo_ticker)
                if approx_base is not None:
                    df, turnover_status, turnover_reason = apply_turnover_rate(df, approx_base)
                    share_base = approx_base
                    st.session_state[f"tor_approx_m_{current_code}"] = approx_note
                    if _upsert_ohlcv_m is not None:
                        try:
                            _upsert_ohlcv_m(
                                yahoo_ticker, df, share_base=share_base,
                                source="share_base_recovered_mobile",
                            )
                        except Exception:
                            pass
            except Exception:
                pass
        has_turnover = turnover_status == TURNOVER_STATUS_CALCULATED
        if has_turnover:
            df = simulate_bs_data(df, share_base)
        
        prev_close_series = df['Close'].shift(1).replace(0, np.nan)
        df['AMP'] = compute_safe_amplitude(df)
        
        for p in periods_sma: 
            df[f'Sum_{p}'] = df['Volume'].rolling(p).sum()
        df['R1'] = df['Sum_7'] / df['Sum_14']
        df['R2'] = df['Sum_7'] / df['Sum_28']
        
        # ===== [改动6.2] 导航栏 =====
        if is_mobile:
            if st.button("◀ 返回總覽", use_container_width=True):
                st.session_state.current_view = ""
                st.rerun()
            st.caption(f"📅 {df.index[-1].strftime('%Y-%m-%d')}")
        else:
            c_nav_prev, c_nav_mid, c_nav_next = st.columns([1, 4, 1])
            with c_nav_prev:
                if st.button("◀ 前一交易日", use_container_width=True):
                    if len(df) >= 2:
                        st.session_state.ref_date = df.index[-2].date()
                        st.rerun()
            with c_nav_mid:
                st.markdown(f"<h3 style='text-align: center; margin: 0;'>基準日: {df.index[-1].strftime('%Y-%m-%d')}</h3>", unsafe_allow_html=True)
            with c_nav_next:
                if st.button("後一交易日 ▶", use_container_width=True):
                    st.session_state.ref_date += timedelta(days=1)
                    st.rerun()
        
        st.divider()
        
        # ===== [改动6.3] 关键指标 =====
        def _last_valid_m(series):
            s = pd.to_numeric(series, errors="coerce").replace(0, np.nan).dropna()
            return float(s.iloc[-1]) if len(s) >= 1 else float("nan")

        def _nth_last_valid_m(series, n_from_last):
            s = pd.to_numeric(series, errors="coerce").replace(0, np.nan).dropna()
            idx = len(s) - 1 - n_from_last
            return float(s.iloc[idx]) if idx >= 0 else float("nan")

        curr_close = _last_valid_m(df["Close"])
        prev_close_raw = _nth_last_valid_m(df["Close"], 1)
        prev_close = prev_close_raw if pd.notna(prev_close_raw) else None
        curr_open = _last_valid_m(df["Open"]) if "Open" in df.columns else float("nan")
        curr_high = _last_valid_m(df["High"]) if "High" in df.columns else float("nan")
        curr_low = _last_valid_m(df["Low"]) if "Low" in df.columns else float("nan")

        has_prev_close = prev_close is not None and pd.notna(prev_close) and prev_close != 0
        chg = (curr_close - prev_close) if (pd.notna(curr_close) and has_prev_close) else float("nan")
        pct = (chg / prev_close * 100) if (pd.notna(chg) and has_prev_close) else float("nan")
        amp = ((curr_high - curr_low) / prev_close * 100) if (pd.notna(curr_high) and pd.notna(curr_low) and has_prev_close) else float("nan")

        def _fmt_price(v, decimals=3):
            if pd.isna(v):
                return "-"
            return f"{float(v):.{decimals}f}"

        def _fmt_chg_line(chg_val, pct_val, decimals_chg=3, decimals_pct=2):
            if pd.isna(chg_val) or pd.isna(pct_val):
                return "-"
            return f"{float(chg_val):+.{decimals_chg}f} ({float(pct_val):+.{decimals_pct}f}%)"

        def _fmt_amp(v, decimals=2):
            if pd.isna(v):
                return "-"
            return f"{float(v):.{decimals}f}%"

        if is_mobile:
            st.metric(
                "現價",
                _fmt_price(curr_close),
                _fmt_chg_line(chg, pct),
            )
            col1, col2, col3 = st.columns(3)
            with col1:
                st.metric("開市", _fmt_price(curr_open))
            with col2:
                st.metric("最高", _fmt_price(curr_high))
            with col3:
                st.metric("最低", _fmt_price(curr_low))
        else:
            c_sum_1, c_sum_2 = st.columns(2)
            with c_sum_1:
                st.metric(
                    "現價",
                    _fmt_price(curr_close),
                    _fmt_chg_line(chg, pct),
                )
                st.metric(
                    "前收市",
                    _fmt_price(prev_close) if has_prev_close else "-",
                )
                st.metric("波幅(AA)", _fmt_amp(amp))
            with c_sum_2:
                st.metric("開市", _fmt_price(curr_open))
                st.metric("最高", _fmt_price(curr_high))
                st.metric("最低", _fmt_price(curr_low))
        
        # ===== [改动6.4] 响应式图表 =====
        end_date_dt = pd.to_datetime(st.session_state.ref_date)
        start_date_6m = end_date_dt - timedelta(days=180)
        display_df = df[df.index >= start_date_6m]
        
        fig_main = go.Figure()
        fig_main.add_trace(
            go.Candlestick(
                x=display_df.index,
                open=display_df["Open"],
                high=display_df["High"],
                low=display_df["Low"],
                close=display_df["Close"],
                name="K線",
            )
        )
        if "SMA_7" in display_df.columns:
            fig_main.add_trace(go.Scatter(x=display_df.index, y=display_df["SMA_7"], line=dict(color="orange"), name="SMA 7"))
        if "SMA_14" in display_df.columns:
            fig_main.add_trace(go.Scatter(x=display_df.index, y=display_df["SMA_14"], line=dict(color="blue"), name="SMA 14"))
        fig_main.update_layout(
            height=520 if not is_mobile else 350, 
            xaxis_rangeslider_visible=True, 
            template="plotly_white", 
            dragmode="pan", 
            uirevision=f"main_price_{current_code}"
        )
        
        responsive_chart(fig_main, title="K線圖", height="auto")
        
        # ===== [改动6.5] 快速信號 =====
        st.markdown("**快速信號**")
        df_sig = df.tail(260).copy()
        df_sig["WR35"] = calculate_willr(df_sig["High"], df_sig["Low"], df_sig["Close"], 35)
        last_sig = df_sig.iloc[-1]
        
        val_sma7 = last_sig.get("SMA_7", np.nan)
        val_sma14 = last_sig.get("SMA_14", np.nan)
        val_wr35 = last_sig.get("WR35", np.nan)
        
        cond_above = (pd.notna(val_sma7) and pd.notna(val_sma14) and (curr_close > float(val_sma7)) and (curr_close > float(val_sma14)))
        cond_wr = (pd.notna(val_wr35) and (float(val_wr35) < -80))
        fzm_trigger = bool(cond_above and cond_wr)
        
        if is_mobile:
            st.write(f"超底(FZM): {'🔴 觸發' if fzm_trigger else '未觸發'}")
            st.write(f"WR35: {'-' if pd.isna(val_wr35) else f'{float(val_wr35):.2f}'}")
            st.write(f"SMA7/14: {'-' if pd.isna(val_sma7) else f'{float(val_sma7):.3f}'} / {'-' if pd.isna(val_sma14) else f'{float(val_sma14):.3f}'}")
        else:
            c_sig_1, c_sig_2 = st.columns(2)
            with c_sig_1:
                st.markdown(f"超底(FZM): {'🔴 觸發' if fzm_trigger else '未觸發'}")
                st.write(f"WR35: {'-' if pd.isna(val_wr35) else f'{float(val_wr35):.2f}'}")
                st.write(f"SMA7/14: {'-' if pd.isna(val_sma7) else f'{float(val_sma7):.3f}'} / {'-' if pd.isna(val_sma14) else f'{float(val_sma14):.3f}'}")
            with c_sig_2:
                st.markdown(f"振蕩(MR): 計算中...")

        st.divider()
        st.markdown('<span id="stock-data"></span>', unsafe_allow_html=True)
        if st.session_state.pop("pending_scroll_target_m", None) == "stock-data":
            components.html(
                """
                <script>
                const doc = window.parent.document;
                const scroll = () => {
                  const target = doc.getElementById('stock-data');
                  if (target) target.scrollIntoView({behavior:'smooth', block:'start'});
                };
                [0,200,600,1200].forEach(delay => window.parent.setTimeout(scroll, delay));
                </script>
                """,
                height=0,
            )
        # ---- L4 第 1 塊（批准 APP-20260829-001）手機版 Pmax20 固定格點 × Dev0~5 六視角
        try:
            pm6m = calc_pmax_index6_matrix_m(df, pmax_window=212, avg_window=3,
                                             dev_offsets=[0,1,2,3,4,5], recent_rows=34)
            st.markdown("##### 🟩 Pmax 20×6 Dev 矩陣（批准版）")
            render_pmax_index6_panel_m(pm6m, prefix=f"p6m_{current_code.replace('.','_')}_")
        except Exception as exc_p6:
            st.info(f"Pmax 20×6 矩陣暫時無法計算：{type(exc_p6).__name__}: {str(exc_p6)[:160]}")
        st.write("")

        # ---- L4 第 1-b 塊（2026-09-02 COT 綠區 A + 綠區 B：5 TI 每日化速率 + U/D 趨勢點擇多數決；手機版縮寫 C7/C14/.../C106）
        try:
            cot5m = calc_cot_ti5_vector_m(df, ti_list=list(COT_5_FIXED_TI_M))
            st.markdown("##### 🟩 COT 每日化速率 × U/D 點擇（TI={7,14,27,57,106}）")
            render_cot_2blocks_m(cot5m, prefix=f"cotm_{current_code.replace('.','_')}_")
        except Exception as exc_cot:
            st.info(f"COT 5 TI 矩陣暫時無法計算：{type(exc_cot).__name__}: {str(exc_cot)[:160]}")
        st.write("")

        # ---- L4 第 2 塊：舊 Sn 三元組（手機版包折疊）
        with st.expander("🟩 Sn 三元組偏差矩陣（舊版）", expanded=False):
            try:
                m_d2 = calc_pmax_dev_matrix_m(df, pmax_window=106, s_divisor=24,
                                              s_min_num=3, s_max_num=9,
                                              avg_window=3, num_rows=3)
                render_pmax_dev_table_m(m_d2, prefix=f"d2m_old_{current_code}_")
            except Exception as exc_d2:
                st.info(f"Sn 三元組無法計算：{type(exc_d2).__name__}: {str(exc_d2)[:120]}")
        st.write("")

        # ---- L4 第 2.5 塊：圖2下降趨勢34行矩陣
        try:
            _ttl_extra = str(current_code or "").strip() or ""
            render_f2_23x6_matrix_m(pm6m, expand_rows=34, expand_cols=34,
                                    prefix=f"f2m_{current_code.replace('.','_')}_",
                                    title_extra=_ttl_extra)
        except Exception as exc_f2:
            st.info(f"下降趨勢34行矩陣暫時無法渲染：{type(exc_f2).__name__}: {str(exc_f2)[:160]}")
        st.write("")

        # ---- L4 第 2.6 塊：圖3上升趨勢34×7矩陣
        try:
            _curr_params_buy_m = (watchlist_data or {}).get(current_code, {}) or {}
            _pb_val_buy_m = None
            try:
                _raw_pb_m = _curr_params_buy_m.get("buy_point_pb")
                if _raw_pb_m is not None:
                    _x = float(_raw_pb_m)
                    if np.isfinite(_x) and _x > 0:
                        _pb_val_buy_m = _x
            except Exception:
                _pb_val_buy_m = None
            if _pb_val_buy_m is None and "Low" in df.columns and not df.empty:
                try:
                    _auto_min_m = float(df.tail(212)["Low"].min())
                    if np.isfinite(_auto_min_m) and _auto_min_m > 0:
                        _pb_val_buy_m = _auto_min_m
                except Exception:
                    _pb_val_buy_m = None
            buy_matrix_m = None
            if _pb_val_buy_m is not None and _pb_val_buy_m > 0:
                buy_matrix_m = calc_buy_point_matrix_m(df, pb_value=_pb_val_buy_m, recent_rows=34)
            if buy_matrix_m is None:
                st.info("上升趨勢 34×7 矩陣：Pb 未設定，請至桌面版 CDM 參數設定 Pb 股價最低值。")
            else:
                st.markdown("##### 🟢 股價上升趨勢 34×7 矩陣（Dev=CP/Pb；Pb*F=Pb×Factor）")
                render_buy_point_matrix_m(buy_matrix_m, expand_rows=34,
                                         prefix=f"buym_{current_code.replace('.','_')}_",
                                         title_extra=str(current_code or "").strip())
                try:
                    if buy_matrix_m.get("ok"):
                        _fd_rows_m = buy_matrix_m.get("factor_dev_rows") or []
                        if _fd_rows_m:
                            last_fd_m = _fd_rows_m[-1]
                            with st.expander("📐 FactorDev 診斷（最新）", expanded=False):
                                st.json({
                                    "date": last_fd_m.get("date"),
                                    "Factor(#)": last_fd_m.get("factor_index") + 1,
                                    "Factor": last_fd_m.get("factor"),
                                    "DatePb (=Pb×Factor)": last_fd_m.get("date_pb"),
                                    "FCPTORAmp (=F×CP×TOR×Amp)": last_fd_m.get("fcpt_amp"),
                                    "FactorDev (=DatePb×FCPTORAmp)": last_fd_m.get("factor_dev"),
                                })
                except Exception:
                    pass
        except Exception as exc_buy:
            st.info(f"上升趨勢34×7矩陣暫時無法渲染：{type(exc_buy).__name__}: {str(exc_buy)[:160]}")
        st.write("")

        render_live_williams_data_list(st, df, current_code, st.session_state.ref_date, mobile=is_mobile)
        st.write("")

        # ---- L4 第 3 塊：最近 40 日數據列表（2026-09-02 格式校準：YYMMDD；Close→CP；TUR3；Amp2）
        try:
            _tail_source = add_ttor_history_columns(df)
            _tail_source["D17"] = calculate_d17_series(_tail_source["Close"])
            tail_df = _tail_source.tail(40).reset_index()
            if len(tail_df) > 0:
                date_col = tail_df.columns[0]
                tail_df["Date"] = pd.to_datetime(tail_df[date_col]).dt.strftime("%y%m%d")
                cols = ["Date"]
                rename_map = {"Date": "Date"}
                if "Close" in tail_df.columns:
                    cols.append("Close")
                    rename_map["Close"] = "CP"
                if "D17" in tail_df.columns:
                    cols.append("D17")
                if "Turnover_Rate" in tail_df.columns:
                    cols.append("Turnover_Rate")
                    rename_map["Turnover_Rate"] = "TUR"
                if "AMP" in tail_df.columns:
                    cols.append("AMP")
                    rename_map["AMP"] = "Amp"
                elif "High" in tail_df.columns and "Low" in tail_df.columns:
                    high = pd.to_numeric(tail_df["High"], errors="coerce")
                    low = pd.to_numeric(tail_df["Low"], errors="coerce")
                    if "Close" in tail_df.columns:
                        prev_close = pd.to_numeric(tail_df["Close"], errors="coerce").shift(1)
                        amp_col = ((high - low) / prev_close.replace(0, np.nan) * 100)
                        tail_df["AMP"] = amp_col
                        cols.append("AMP")
                        rename_map["AMP"] = "Amp"
                cols.extend([column for column in TTOR_HISTORY_COLUMNS if column in tail_df.columns])
                show_cols_t = [c for c in cols if c in tail_df.columns]
                if show_cols_t:
                    show_df = tail_df[show_cols_t].rename(columns=rename_map)
                    if "TUR" in show_df.columns:
                        show_df["TUR"] = pd.to_numeric(show_df["TUR"], errors="coerce").round(3)
                    if "Amp" in show_df.columns:
                        show_df["Amp"] = pd.to_numeric(show_df["Amp"], errors="coerce").round(2)
                    for _ttor_col_m in TTOR_HISTORY_COLUMNS:
                        if _ttor_col_m in show_df.columns:
                            show_df[_ttor_col_m] = pd.to_numeric(
                                show_df[_ttor_col_m], errors="coerce"
                            ).round(2)
                    st.markdown("##### 📋 數據列表（最近 40 日）")
                    _show_formats_m = {"D17": "{:+.2f}%"}
                    _show_formats_m.update({
                        column: formatter
                        for column, formatter in {
                            "CP": format_cp_display,
                            "TUR": TUR_DISPLAY_FORMAT,
                            "Amp": AMP_DISPLAY_FORMAT,
                        }.items()
                        if column in show_df.columns
                    })
                    _show_formats_m.update({
                        column: TTOR_DISPLAY_FORMAT
                        for column in TTOR_HISTORY_COLUMNS
                        if column in show_df.columns
                    })
                    _show_styled_m = show_df.style.format(_show_formats_m, na_rep="—")
                    if hasattr(_show_styled_m, "map"):
                        _show_styled_m = _show_styled_m.map(
                            lambda value: "background-color:#fde047;color:#991b1b;font-weight:800" if is_d17_triggered(value) else "",
                            subset=["D17"],
                        )
                    else:
                        _show_styled_m = _show_styled_m.applymap(
                            lambda value: "background-color:#fde047;color:#991b1b;font-weight:800" if is_d17_triggered(value) else "",
                            subset=["D17"],
                        )
                    st.dataframe(_show_styled_m, use_container_width=True, hide_index=True, height=240)
                    with st.expander("🔎 TOR / Amp 計算來源（最新列）", expanded=False):
                        _ta_diag_m = build_tor_amp_diagnostics(
                            df.tail(2), ticker=current_code, share_base=share_base,
                            price_source="versioned_sqlite_cache_or_live_ohlcv",
                            share_base_method="total_issued",
                            share_base_source="verified_override_or_yahoo_total_shares",
                            share_base_confidence="see provider warning/log",
                        )
                        st.dataframe(_ta_diag_m.tail(1), use_container_width=True, hide_index=True)
        except Exception as exc_t:
            st.info(f"數據列表暫時無法顯示：{type(exc_t).__name__}: {str(exc_t)[:120]}")

# ===== [改动7] 底部导航 (手机端) =====
if is_mobile:
    st.markdown("---")
    st.markdown("### 📱 快速導航")
    nav_cols = st.columns(4)
    nav_items = [
        {"label": "🏠Home", "key": "home"},
        {"label": "📊Detail", "key": "detail"},
        {"label": "💼Fav", "key": "fav"},
        {"label": "⚙️More", "key": "more"},
    ]
    
    for col, item in zip(nav_cols, nav_items):
        with col:
            if st.button(item["label"], use_container_width=True, key=f"nav_{item['key']}"):
                if item["key"] == "home":
                    st.session_state.current_view = ""
                    st.rerun()
                else:
                    st.info(f"✓ {item['label']} 頁面開發中...")

# ===== 开发者工具 =====
optimizer.toggle_mobile_mode()
