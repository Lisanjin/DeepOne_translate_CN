"""Patch a DeepOne project.js to load translations from GitHub Pages."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path


GITHUB_PAGES_BASE = "https://lisanjin.github.io/DeepOne_translate_CN/"
GITHUB_URL_FIELD = "__deeponeModGithubUrl"
FALLBACK_URL_FIELD = "__deeponeModFallbackUrl"
IDENTIFIER = r"[$A-Za-z_][$\w]*"


class PatchError(RuntimeError):
    """Raised when project.js no longer matches the expected structure."""


def _expect_one(
    pattern: re.Pattern[str],
    source: str,
    label: str,
) -> re.Match[str]:
    matches = list(pattern.finditer(source))
    if len(matches) != 1:
        raise PatchError(
            f"Expected exactly one {label}, found {len(matches)}. "
            "The upstream project.js format may have changed."
        )
    return matches[0]


def _method_bounds(
    source: str,
    method_name: str,
    next_method_name: str,
) -> tuple[int, int]:
    start_pattern = re.compile(
        rf"{re.escape(method_name)}\s*:\s*function\s*\("
    )
    start = _expect_one(start_pattern, source, method_name).start()
    end_pattern = re.compile(
        rf",\s*{re.escape(next_method_name)}\s*:\s*function\s*\("
    )
    end_match = end_pattern.search(source, start)
    if end_match is None:
        raise PatchError(
            f"Could not find {next_method_name} after {method_name}."
        )
    return start, end_match.start()


def _patch_load_adv(source: str) -> str:
    start, end = _method_bounds(source, "loadAdvFileEx", "loadFileExInner")
    method = source[start:end]

    header_pattern = re.compile(
        rf"loadAdvFileEx\s*:\s*function\s*\("
        rf"(?P<name>{IDENTIFIER})\s*,\s*"
        rf"(?P<path>{IDENTIFIER})\s*,\s*"
        rf"(?P<md5>{IDENTIFIER})\s*,\s*"
        rf"(?P<callback>{IDENTIFIER})\s*\)\s*\{{"
    )
    header = _expect_one(header_pattern, method, "loadAdvFileEx header")
    name_var = header.group("name")
    md5_var = header.group("md5")

    call_pattern = re.compile(
        rf"this\.loadFileExInner\(\s*{re.escape(name_var)}\s*,\s*"
        rf"(?P<file_type>{IDENTIFIER})\s*,\s*"
        rf"(?P<remote_url>{IDENTIFIER})\s*,\s*"
        rf"{re.escape(md5_var)}\s*,"
    )
    call = _expect_one(call_pattern, method, "ADV loadFileExInner call")
    remote_url_var = call.group("remote_url")
    github_base_literal = json.dumps(GITHUB_PAGES_BASE, ensure_ascii=True)

    injection = (
        f"this.{GITHUB_URL_FIELD}=null,"
        f"this.{FALLBACK_URL_FIELD}=null;"
        f'if({name_var}.startsWith("download/adv/text/")){{'
        f"this.{FALLBACK_URL_FIELD}={remote_url_var};"
        f"this.{GITHUB_URL_FIELD}={github_base_literal}+{name_var};"
        f"{remote_url_var}=this.{GITHUB_URL_FIELD};"
        "}"
    )
    patched_method = method[: call.start()] + injection + method[call.start() :]
    return source[:start] + patched_method + source[end:]


def _patch_load_file_inner(source: str) -> str:
    start, end = _method_bounds(source, "loadFileExInner", "retry")
    method = source[start:end]

    header_pattern = re.compile(
        rf"loadFileExInner\s*:\s*function\s*\("
        rf"(?P<logical_name>{IDENTIFIER})\s*,\s*"
        rf"(?P<file_type>{IDENTIFIER})\s*,\s*"
        rf"(?P<remote_arg>{IDENTIFIER})\s*,\s*"
        rf"(?P<md5>{IDENTIFIER})\s*,\s*"
        rf"(?P<callback>{IDENTIFIER})\s*\)\s*\{{\s*"
        rf"var\s+(?P<self>{IDENTIFIER})\s*=\s*this\s*,"
    )
    header = _expect_one(header_pattern, method, "loadFileExInner header")
    self_var = header.group("self")

    web_load_pattern = re.compile(
        rf"(?P<prefix>cc\.loader\.load\("
        rf"(?P<active_url>{IDENTIFIER})\s*,\s*"
        rf"function\s+(?P<retry_func>{IDENTIFIER})\("
        rf"(?P<error>{IDENTIFIER})\s*,\s*"
        rf"(?P<content>{IDENTIFIER})\)\s*\{{)"
        rf"\s*if\s*\(\s*(?P=error)\s*\)"
    )
    web_load = _expect_one(
        web_load_pattern,
        method,
        "Web cc.loader.load handler",
    )
    active_url_var = web_load.group("active_url")
    retry_func_var = web_load.group("retry_func")
    error_var = web_load.group("error")
    web_fallback = (
        web_load.group("prefix")
        + f"if({error_var}&&"
        + f"{active_url_var}==={self_var}.{GITHUB_URL_FIELD}&&"
        + f"{self_var}.{FALLBACK_URL_FIELD}){{"
        + f"{active_url_var}={self_var}.{FALLBACK_URL_FIELD},"
        + f"{self_var}.{FALLBACK_URL_FIELD}=null;"
        + f"return void cc.loader.load({active_url_var},{retry_func_var});"
        + "}"
        + f"if({error_var})"
    )
    method = (
        method[: web_load.start()]
        + web_fallback
        + method[web_load.end() :]
    )

    native_retry_pattern = re.compile(
        rf"{re.escape(self_var)}\.downloader\.createDownloadFileTask\("
        rf"(?P<active_url>{IDENTIFIER})\s*,\s*"
        rf"(?P<local_path>{IDENTIFIER})\)"
    )
    native_retry = _expect_one(
        native_retry_pattern,
        method,
        "native downloader retry call",
    )
    native_url_var = native_retry.group("active_url")
    local_path_var = native_retry.group("local_path")

    native_error_pattern = re.compile(
        rf"(?P<prefix>this\.downloader\.setOnTaskError\(function\("
        rf"{IDENTIFIER}\s*,\s*{IDENTIFIER}\s*,\s*"
        rf"{IDENTIFIER}\s*,\s*{IDENTIFIER}\)\s*\{{)"
    )
    native_error = _expect_one(
        native_error_pattern,
        method,
        "native downloader error handler",
    )
    native_fallback = (
        native_error.group("prefix")
        + f"if({native_url_var}==={self_var}.{GITHUB_URL_FIELD}&&"
        + f"{self_var}.{FALLBACK_URL_FIELD}){{"
        + f"{native_url_var}={self_var}.{FALLBACK_URL_FIELD},"
        + f"{self_var}.{FALLBACK_URL_FIELD}=null,"
        + f"{self_var}.curDownLoadTime=1;"
        + f"return void {self_var}.downloader.createDownloadFileTask("
        + f"{native_url_var},{local_path_var});"
        + "}"
    )
    method = (
        method[: native_error.start()]
        + native_fallback
        + method[native_error.end() :]
    )

    # Touch events use loadFileEx/TextAsset instead of loadAdvFileEx. Redirect
    # after the original URL has been resolved so a missing translation can
    # fall back to the exact same HD/LD resource on both browser and native.
    native_branch = _expect_one(
        re.compile(r"cc\.sys\.isNative"), method, "native/web loader branch"
    )
    logical_name = header.group("logical_name")
    touch_path = r"/^\/?(?:download\/)?specialRoom\/[0-9]+\/event\/r\/[0-9]+\.txt$/"
    normalized_path = f'{logical_name}.replace(/^\\/?(?:download\\/)?/,"")'
    touch_redirect = (
        f"({touch_path}.test({logical_name})?("
        f"this.{FALLBACK_URL_FIELD}={active_url_var},"
        f"this.{GITHUB_URL_FIELD}={json.dumps(GITHUB_PAGES_BASE)}+"
        f'"download/"+{normalized_path},'
        f"{active_url_var}=this.{GITHUB_URL_FIELD}):0,cc.sys.isNative)"
    )
    method = method[:native_branch.start()] + touch_redirect + method[native_branch.end():]
    return source[:start] + method + source[end:]


def _patch_native_adv_update_check(source: str) -> str:
    pattern = re.compile(
        rf"var\s+(?P<result>{IDENTIFIER})\s*=\s*"
        rf"this\.isResNeedUpdate\("
        rf"(?P<storage>{IDENTIFIER})\s*,\s*"
        rf"(?P<normal_storage>{IDENTIFIER})\s*,\s*"
        rf"(?P<name>{IDENTIFIER})\s*,\s*"
        rf"(?P<md5>{IDENTIFIER})\s*\);"
    )
    match = _expect_one(pattern, source, "isResNeedUpdate call")
    result_var = match.group("result")
    name_var = match.group("name")
    injection = (
        match.group(0)
        + f'if({name_var}.startsWith("adv/text/")||'
        + rf"/^\/?specialRoom\/[0-9]+\/event\/r\/[0-9]+\.txt$/.test({name_var})){{"
        + f"{result_var}.need=true;"
        + "}"
    )
    return source[: match.start()] + injection + source[match.end() :]


MASTERDATA_ROUTE = r"""
function loadTranslatedMasterData(api, params, officialUrl, done, officialGet) {
    var base = %s;
    var officialPrefix = %s;
    if (%s || api.type !== "binary" ||
        officialUrl.split("?")[0] !== officialPrefix + api.path) {
        return officialGet();
    }
    var room = api.path === "room/getMasterData";
    var character = /^character\/getMasterTextData([2-5]?)$/.exec(api.path);
    if (!room && !character) return officialGet();

    var url = base + api.path;
    if (params && params.length) {
        if (params.length !== 1 || params[0].key !== "v") return officialGet();
        url += "?v=" + encodeURIComponent(params[0].value);
    }

"""

WEB_MASTERDATA_REQUEST = """    var xhr = new XMLHttpRequest();
    var settled = false;
    function fallback() {
        if (settled) return;
        settled = true;
        officialGet();
    }
    xhr.onerror = xhr.ontimeout = xhr.onabort = fallback;
    xhr.onload = function () {
        if (settled) return;
        if (xhr.status !== 200 || !xhr.response || !xhr.response.byteLength) return fallback();
%s        settled = true;
        done(null, xhr.response);
    };
    try {
        xhr.open("GET", url, true);
        xhr.withCredentials = false;
        xhr.responseType = "arraybuffer";
        xhr.timeout = 8000;
        xhr.send();
    } catch (error) {
        fallback();
    }
}
"""


# The native JSB loader delivers binary data through readyState and uses a JS
# timer to abort stalled requests. Hand the original ArrayBuffer to the game.
ANDROID_MASTERDATA_REQUEST = """    var xhr = cc.loader.getXMLHttpRequest();
    var settled = false;
    var timer;
    function fallback(abort) {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        try {
            if (abort) xhr.abort();
        } finally {
            officialGet();
        }
    }
    xhr.onerror = xhr.onabort = function () { fallback(false); };
    xhr.onreadystatechange = function () {
        if (settled || xhr.readyState !== 4) return;
        if (xhr.status !== 200 || !xhr.response || !xhr.response.byteLength) return fallback();
%s        settled = true;
        clearTimeout(timer);
        done(null, xhr.response);
    };
    try {
        xhr.open("GET", url, true);
        xhr.responseType = "arraybuffer";
        timer = setTimeout(function () { fallback(true); }, 8000);
        xhr.send();
    } catch (error) {
        fallback(false);
    }
}
"""

MASTERDATA_VALIDATION = """        var data;
        try {
            data = msgpack.decode(new Uint8Array(xhr.response));
        } catch (error) {
            return fallback();
        }
        if (!data || (room
            ? !Array.isArray(data.RoomMain) || !Array.isArray(data.SpecialRoomText)
            : !Array.isArray(data["CharacterText" + character[1]]))) return fallback();
"""


def _patch_masterdata(source: str, *, android: bool) -> str:
    start = _expect_one(
        re.compile(r"\bRESTClient\s*:\s*\[\s*function\s*\("), source, "RESTClient module"
    ).start()
    end = source.find("cc._RF.pop()", start)
    if end < 0:
        raise PatchError("Could not find end of RESTClient module")
    module = source[start:end]
    graft = _expect_one(
        re.compile(rf'Object\.defineProperty\(\s*{IDENTIFIER}\s*,\s*"graft"\s*,'),
        module, "RESTClient.graft",
    )
    prepare = _expect_one(
        re.compile(rf"(?P<url>{IDENTIFIER})\s*=\s*this\._prepareUrl\(\s*{IDENTIFIER}\s*,\s*"
                   rf"(?P<params>{IDENTIFIER})\s*\)"),
        module, "RESTClient URL preparation",
    )
    # Retain the original signed GET expression as a deferred fallback. Capture
    # the minified bindings from this build so an identifier rename is harmless.
    if android:
        pattern = re.compile(
            rf'if\s*\(\s*"GET"\s*===\s*(?P<api>{IDENTIFIER})\.method\s*\)\s*\{{'
            rf'(?P<get>\s*\([^;]+?\.getAuthorization\([^;]+?;\s*return\s+"binary"\s*===\s*'
            rf'(?P=api)\.type\s*\?\s*{IDENTIFIER}\.httpGetBinary\(\s*{re.escape(prepare["url"])}'
            rf'\s*,\s*{IDENTIFIER}\s*,\s*(?P<callback>{IDENTIFIER})\s*\)\s*:\s*'
            rf'{IDENTIFIER}\.httpGetJson\([^;()]*\)\s*;)\s*\}}'
        )
        platform_guard = "!cc.sys.isNative || cc.sys.os !== cc.sys.OS_ANDROID"
        domain = "prod-app-r.tc.deepone-online.com"
        transport = ANDROID_MASTERDATA_REQUEST
    else:
        pattern = re.compile(
            rf'return"GET"===(?P<api>{IDENTIFIER})\.method\?'
            rf'(?P<get>\(\([^;]+?\.httpGetBinary\({re.escape(prepare["url"])},{IDENTIFIER},'
            rf'(?P<callback>{IDENTIFIER})\):{IDENTIFIER}\.httpGetJson\([^;()]*\)\))'
            rf':"POST"===(?P=api)\.method\?'
        )
        platform_guard = "cc.sys.isNative"
        domain = "prod-web-r.tc.deepone-online.com"
        transport = WEB_MASTERDATA_REQUEST

    dispatch = _expect_one(pattern, module, "RESTClient GET dispatch")
    # Android has a statement block including its return, Web a ternary expression.
    original_get = dispatch["get"] if android else "return " + dispatch["get"]
    wrapped = (
        f'loadTranslatedMasterData({dispatch["api"]},{prepare["params"]},{prepare["url"]},'
        f'{dispatch["callback"]},function(){{{original_get}}})'
    )
    if android:
        wrapped = "\nreturn " + wrapped + ";"
    helper = MASTERDATA_ROUTE % (
        json.dumps(GITHUB_PAGES_BASE + "api/"),
        json.dumps(f"https://{domain}/deep-one/api/"),
        platform_guard,
    ) + transport % MASTERDATA_VALIDATION
    module = module[:dispatch.start("get")] + wrapped + module[dispatch.end("get"):]
    module = module[:graft.start()] + helper + module[graft.start():]
    return source[:start] + module + source[end:]


def _patch_project_js(
    source: str, *, web_masterdata: bool = True, android_masterdata: bool = False,
) -> str:
    if GITHUB_URL_FIELD in source or FALLBACK_URL_FIELD in source:
        raise PatchError("project.js already contains the direct-CDN patch")

    patched = _patch_load_adv(source)
    patched = _patch_load_file_inner(patched)
    patched = _patch_native_adv_update_check(patched)

    if patched.count(GITHUB_PAGES_BASE) != 2:
        raise PatchError("GitHub Pages URLs were not injected for ADV and touch events")
    if patched.count(GITHUB_URL_FIELD) < 4:
        raise PatchError("Direct-CDN patch validation failed")

    if android_masterdata or web_masterdata:
        patched = _patch_masterdata(patched, android=android_masterdata)
    return patched


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary_path, path)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise


def _patch_comment(original: bytes) -> str:
    patch_time = datetime.now().strftime("%Y-%m-%d %H-%M-%S")
    original_md5 = hashlib.md5(original).hexdigest()
    return (
        f"// patch_data: {patch_time}"
        f"\n// md5:{original_md5}"
        "\n// [Lisanjin/DeepOne_translate_CN]"
        "(https://github.com/Lisanjin/DeepOne_translate_CN)\n"
    )


def update(
    input_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    *,
    web_masterdata: bool = True,
    android_masterdata: bool = False,
) -> bool:
    """Atomically write a patched copy; return False if only its date differs."""

    input_file = Path(input_path).resolve(strict=True)
    output_file = Path(output_path).resolve(strict=False)
    if input_file == output_file:
        raise ValueError("input_path and output_path must be different files")

    source_bytes = input_file.read_bytes()
    try:
        source = source_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"{input_file} is not valid UTF-8") from error

    patched_js = _patch_project_js(
        source, web_masterdata=web_masterdata, android_masterdata=android_masterdata,
    )
    patched = (_patch_comment(source_bytes) + patched_js).encode("utf-8")
    # The first line contains the patch time, not a change to the game script.
    # Compare the remaining metadata and code so repeated runs stay unchanged.
    if output_file.is_file():
        current = output_file.read_bytes()
        if current.partition(b"\n")[2] == patched.partition(b"\n")[2]:
            return False
    _atomic_write(output_file, patched)
    return True


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", default="project.js")
    parser.add_argument("output", nargs="?", default="project_patched.js")
    target = parser.add_mutually_exclusive_group()
    target.add_argument(
        "--web-masterdata", action=argparse.BooleanOptionalAction, default=True,
        help="include the six translated FANZA Web masterdata routes (enabled by default)",
    )
    target.add_argument(
        "--android-masterdata", action="store_true",
        help="build the six translated routes for the R Android native script",
    )
    args = parser.parse_args()
    update(args.input, args.output, web_masterdata=args.web_masterdata,
           android_masterdata=args.android_masterdata)
