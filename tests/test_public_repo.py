"""Public-repo checks (offline, no API key): example files, synthetic end-to-end map, labels,
flag rules, key masking over mocked HTTP, Windows-safe file encoding and a secret-pattern self-scan."""
import ast
import base64
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import make_sample_map as ex  # noqa: E402
from tracer.config import RpcConfig  # noqa: E402
from tracer.flags import load_rules  # noqa: E402
from tracer.labels import Label, LabelBook, is_valid_address, load_seeds  # noqa: E402
from tracer.output import build_payload, compute_cex_hits  # noqa: E402
from tracer.rpc import SolanaRpc  # noqa: E402


def test_example_dev_wallets_are_valid_and_marked_example():
    seeds = load_seeds(ROOT / "dev_wallets.example.json")
    assert len(seeds) >= 1
    assert all(is_valid_address(a) and "EXAMPLE" in v["label"] for a, v in seeds.items())


def test_env_example_has_no_values():
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, _, val = line.partition("=")
            assert val.strip() == "", f"{key} must be empty in .env.example"


def test_gitignore_blocks_private_files():
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for pat in (".env", "dev_wallets.json", "output/", "data/cache.db", "data/custom_labels.json", "flags.csv", "watch.txt"):
        assert pat in gi


def test_synthetic_graph_shared_funder_split_and_cex():
    g = ex.build_example()
    assert ex.FUNDER in g.shared_nodes()                      # one wallet funded both devs
    assert g.nodes[ex.FUNDER].seeds == {ex.DEV1, ex.DEV2}
    assert tuple(sorted((ex.DEV1, ex.DEV2))) in g.seed_links()
    assert len(g.nodes[ex.DEV2].splits) == 1                  # fan-out to 6 wallets within minutes
    assert g.nodes[ex.CEX].type == "cex"
    payload = build_payload(g, {}, [], {}, "combined")
    hits = compute_cex_hits(payload, 5)
    assert ex.DEV1 in hits and any(h["exchange"] == "ExampleEx" for h in hits[ex.DEV1])


def test_sample_map_html_is_written(tmp_path):
    out = ex.main(tmp_path / "map.html")
    html = out.read_text(encoding="utf-8")
    assert "EXAMPLE Dev 1" in html and ex.FUNDER in html and "__DATA__" not in html


def test_custom_label_wins_over_cex_list():
    a = ex.fake_addr("labelled")
    book = LabelBook({a: Label("Some CEX", "cex", "Ex")}, {a: Label("my wallet", "wallet", "", "custom")})
    assert book.get(a).label == "my wallet" and not book.is_stop(a)
    book2 = LabelBook({a: Label("Some CEX", "cex", "Ex")}, {})
    assert book2.is_stop(a)


def test_flag_rules_example_loads():
    rules = load_rules(ROOT / "flag_rules.example.json")
    assert rules["shared"]["enabled"] is True and rules["split"]["min_wallets"] >= 2


def test_api_key_never_leaks_in_errors_over_mocked_http():
    class Resp:
        status_code, headers, text = 500, {}, "boom https://rpc.example/?api-key=FAKEKEY0000"

        def json(self):
            return {}

    rpc = SolanaRpc([RpcConfig(url="https://rpc.example/?api-key=FAKEKEY0000", kind="helius", rps=1000,
                               workers=1, batch_size=1, secrets=["FAKEKEY0000"])], max_retries=1, log=lambda *x: None)
    rpc.session.post = lambda url, json=None, timeout=None: Resp()
    rpc._backoff = lambda *a, **k: None
    try:
        rpc.call("getSlot", [])
    except Exception as e:  # noqa: BLE001
        assert "FAKEKEY0000" not in str(e)
    assert "FAKEKEY0000" not in rpc._safe("error at https://rpc.example/?api-key=FAKEKEY0000")


def test_text_files_opened_with_utf8():
    """Windows defaults to cp1252: every text-mode open()/read_text()/write_text() must pass encoding=."""
    bad = []
    for f in [ROOT / "trace.py", *(ROOT / "tracer").glob("*.py"), *(ROOT / "tools").glob("*.py")]:
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if not isinstance(n, ast.Call):
                continue
            fn = n.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            kws = {k.arg for k in n.keywords}
            if name in ("read_text", "write_text") and "encoding" not in kws:
                bad.append(f"{f.name}:{n.lineno}")
            if name == "open" and not (isinstance(fn, ast.Attribute) and getattr(fn.value, "id", "") in ("os", "webbrowser")):
                mode = next((a.value for a in n.args[1:2] if isinstance(a, ast.Constant)), None)
                mode = next((k.value.value for k in n.keywords if k.arg == "mode" and isinstance(k.value, ast.Constant)), mode)
                if "encoding" not in kws and not (mode and "b" in mode):
                    bad.append(f"{f.name}:{n.lineno}")
    assert bad == []


SECRET_PATTERNS = [r"AIza[0-9A-Za-z_\-]{35}", r"\bxai-[A-Za-z0-9]{20,}", r"\bsk-[A-Za-z0-9]{20,}",
                   r"\b\d{8,10}:[A-Za-z0-9_\-]{35}\b", r"\bghp_[A-Za-z0-9]{30,}",
                   r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"]


def test_no_secret_patterns_outside_tests():
    hits = []
    for f in ROOT.rglob("*"):
        if not f.is_file() or {"tests", "vendor", ".git", ".venv", "venv", "output", "data"} & set(f.relative_to(ROOT).parts[:1]):
            continue
        if f.suffix not in {".py", ".md", ".json", ".txt", ".bat", ".sh", ".yml", ".example", ".html", ".csv"}:
            continue
        t = f.read_text(encoding="utf-8", errors="ignore")
        hits += [f"{f.name}:{p}" for p in SECRET_PATTERNS if re.search(p, t)]
    assert hits == []


# ---------------------------------------------------------------------------------------------------------
# Public-repo guard, round 2: (1) every base58 wallet address / signature in tests/fixtures is synthetic
# ("Fake" prefix) apart from an allowlist of public program IDs; (2) a sha256 denylist of the lower-cased
# forbidden coin/brand names and real addresses/signatures, so this test never spells out a real name.
# Tokens are maximal [a-z0-9_] runs, so code words such as ``timedelta`` / ``sol_delta`` are not matched.
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

PUBLIC_PROGRAM_IDS = {
    "11111111111111111111111111111111",                 # System Program
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",      # SPL Token
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",      # Token-2022
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",      # Associated Token
    "So11111111111111111111111111111111111111112",       # Wrapped SOL mint
    "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P",       # pump.fun
    "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA",       # PumpSwap
    "pfeeUxB6jkeY1Hxd7CsFCAjcbHA9rWtchMGdZ6VojVZ",       # pump.fun fees
    "Cw8CFyM9FkoMi7K7Crf6HNQqf4uEMzpKw6QNghXLvLkY",       # Jito tip payment account (public: https://jito-foundation.gitbook.io/mev/mev-payment-and-distribution/on-chain-addresses)
}

# sha256 of lower-cased forbidden names (7) and real or unverified addresses/signatures (224).
DENY_NAME_SHA256 = frozenset({
    "4f4a9410ffcdf895c4adb880659e9b5c0dd1f23a30790684340b3eaacb045398",
    "7e72b44f51e0f9ae9c8194b90c3501b4ac3531aab81fbc0740027041e1b653a6",
    "861a59ab8affe8ebbe02f15497cd094d202b0bbafb0bf6a5e14ec5fbbd898439",
    "d6a94ef07705e8e5816954f43486665d6660249abce81e2810bbc07127195fae",
    "eb330e7b2f186cf9b14e4c2e531c40f3f60b4047449a40514b46c3882f5c223f",
    "f34bf4bf7a8cdae9270e5fd1042ea0be7b1c3a2090319aca6fc9f932a8b507d2",
    "f805bcb3efc982ec60744b3cc23f11ed1a4a0c4b783f345c1dc64ebab616da91",
})
DENY_ADDRESS_SHA256 = frozenset({
    "b27281e4445b7907ae9237b42d26c88bb8a3469259809a5e9ca7417f225e3337",
    "00e61352f12833be9f4e9f7db5372f7f959212be655d759fdd99a8f9dc61b6f8",
    "00f1c86fa797ad8bceff559545f417ef37e3b47c80b60cf50367575a6a22a70c",
    "02e3b893121d498cfa24d9dfcdfcd54994fee498ae76c6a5b65464bfa1661e91",
    "04cfe6c251de3712b32d056ace66a92a4d43f1567b63bdb0084935d9f6e713fe",
    "0532e60474e20e6bd028b8512499ca66e1fc5fb8ef35a230cdd999ae80560b2d",
    "06fa3d9e1aa5c3361344b2a767a3ee2d81ca75ade983c8096952bf3611e9a2d4",
    "075ff5e3e0dfad3ab3016c873302453cf6a5c0e6bcb93f58dfaeb3f398d453f2",
    "076bb25c79baba3b55d6434137097bae4f22d5d4fc5149a17afc2eb3dffe8e96",
    "07fa665593aaf999214c71c2feffe711a095ccb06f271c9b19f5d2296c8d518a",
    "0832903c796808054c19df9828c38f6762327a2d8d0cc03a67021e0aa92ddb69",
    "083f5828958e1a4a59d90e0392ac8d82c16472b59217b6d46a63a703866003a8",
    "088e744751b17ef7c4de27444d13c2cd6dadd46c1a5a7d96ed2d9bd4b4e1c879",
    "0910996cdaf2227fe29d0bab4f3eb35a412af5bd18a75d9a0e27d66d5d093cfa",
    "09dc0a682d1c253a32af00dcc39d1df531fcd63d5d179f3ac4384006349211e8",
    "1244a51bab26157baad790b611f8a3afad695a48ca8358167677f647c0f80582",
    "126ff16aafe350eb8323e6d0ec96bea2e431ec942aed0d7d0e3719a924c302ca",
    "128988afcf32104a792a59ae4209b995a3da46806fd7a409f94ae287c91ffcf4",
    "12a658e19e832c0e141890410f4ea5bfd6dd4bc787bae6a52fb8930648172f0f",
    "1478ab8639cf9724d3ba6014b10c221a4cdc230a1cfa3966e6c3651fe985c7c9",
    "14b99d2c3dbf448431589f1b614f5b4f1a310735a7077b46f49cf6014d5562e1",
    "1661c6a0169e53be6fcaaf4f72e4797a361f739a15c6d9b81c770dfaa1e48027",
    "1824d9af722347c57a526452ad3ac77b1e70b241d1ab0a4df21346da3082a8f4",
    "185615ff5687430df3c687e2fcb99f05bd866a1057ff5995ba81777bda8788ec",
    "18b728f2c7915d1956bdc55d7431cb13fbbeacbed2d7cb0b1dc8bfc51bc1e05b",
    "19ab4cf77382d9f3fe99924a5fc28e62cea3d8181e9c459dd6ad064dfbf3ede2",
    "19ac50110d4aa50004c5ea13bcde842804934333e1bedf61398c5741627f5ab6",
    "19e1a27ac35eacaba6454176a3a4cfef3d35d342ac74304ef0c488b6df74bbf0",
    "1a0d9654611980ed25e718ba6e1126e2e560718a76dbfcca8c077d8d5d28c09a",
    "1bff98935639c9bc8910a23954e55be6091a1498f1946d5000663da2c8ed51dc",
    "1c932440433ca34bfebc8bda523f5f3abf7724ab4a29af5b0413a7b0fec4871f",
    "1e4a301996b05fa1c4d88f7f89bd5d68d176fc49f17c5900fa0e51c60a7be3c5",
    "1e508037f9671c38a1b2ba8c6f0a88d052a29ee3d0d32b5a4bf4b2837d9afd5a",
    "1f75284d4c723db319d94d8d0c4af8cd05fdc4c99da66b6215c0aad8913e574e",
    "1fbb818eb9d7f903c7de1ac9381abdbc7cd22c885260770f7c684e067ee676d9",
    "200e4bfbd562b66fed41d417e7c1ea7d1bf23d0205431ae2b847f4cc8e742125",
    "2080bc5e4b3e86c89ef1228bae04348d7687e2e7f3667f08d1ac5f365476b243",
    "20e3744f9695a408d2c4d5f32f2edf12a2ef2e1c0db24d70f014e8f599f06c61",
    "2109b5312e68ffb6bb8441ec8655a8fd5ac3d0ff29b80ef819293cd75ceccd95",
    "21827ca6fa0f03c908e3d0d8cf595566b8b02bef44a8c912c602c3981b256a27",
    "22f3bd5e4fd3c25ee6dabda8b1995d00c9bfbdbc05f922ec7531fd369e1170ad",
    "2356686ecf6d3e03afd365c1ccdd8792cde666136619189c1ef03e505c586e3e",
    "24bd9d0e8efd75cff05d471476e09baf3d95a358a098d76efd0e7621c7732f46",
    "25bfef85a9ee26057eecef10c30c8fbbb08573f50902ad1397b02b79752144d8",
    "260879e48db5813ee039ef62b781e3171fa26e2642a55c59a9cc038124fd0c34",
    "27e9e68fb117d340fb358ab35e9a316d7e8e2b969954043626eb3489ee3d5118",
    "28566d7c84c6aa3723f62d5c02fb88601379cf09c31c6aa507f27e607a255a29",
    "299bad5e0ef1e8e4ea07193b7850edaedba584922473c2ed09284c77688223b8",
    "2a4d1b95d714b302d1bee6837ed1dd722dfe8994052063084611a88de37ab7ed",
    "2cb87a0067e05de8c6859dcf9877dc6f7596d51df215e607b17e56b5448cb363",
    "2ccc65730b73d3526d41ba0aa4ce502b0d424e554dc6beedde3bc6134740a08a",
    "2e2535f949ab7a876c7dd16efb3994606545be7d96b076bf9ca89374a1bfe2ad",
    "2e7270cfef713bc577e1f17540d10fab45dafab4f0dea8d6232c609f25557fa5",
    "2f6989986306a110d4230450d874a1e988a4d30deaef4ff7095926d5fe0df09e",
    "320557e3dd022f73bf2805a0104ea85cf6782dc63438a30b5bacd9bc50815fb7",
    "3230f647ad9369be755575fc64ab328cc0bcc44d095c646dc8bf6f8162b41139",
    "34ba71f6a0c2264359460443ed8977af8fdf8d919b36182ee060344fbba317ab",
    "37090efeaa5dfc61c8cbc616b8635e4baef151f3e1a67bd71e576cc70eda6081",
    "393970a1b5143946f858f32a20133a87b3d58b4681ea16299c3668fe1a60ee3d",
    "398d7fd07483c8cbd8e67d0c1123ad1fe0bd8c224ca549ca75f0795fa465519d",
    "3a627df39df96aa3931ad6fea9b929861d25f106ce62cb2a01573c0914635c35",
    "3ace168f224502fd27aeffdf81c0ea71b73370e45714b4af63b9d44cbbec39ec",
    "3bc82149c869bb8d0fd1bb97ae858c5abd7663b39b355c3dcd4277939c2322c5",
    "3d88f3d8de3356d737a1f95f3611b3bfa356f43e6ad9a97c2bb50a75606d5d61",
    "419e6e8e473407f1396ce1eaa74641f28d764aa8268947a5c87ed3327702afcd",
    "46a1bf02583bf90ea94f766cd5e140ad28e42f4bdbd86bd9410d25f585c1ddf6",
    "4a565ba446589415f200d64e6402ac4c13135f8f2f5acdafa340805d8bd79b54",
    "4c8235c33c46e79ee639812c8fbd7bf0b1ca0a584a099a38feef0e7dac0c177e",
    "4cbcd8ef1ff974f643236c414a0ef952f888032357139842d2f281fe5f03dd58",
    "4de2cf5ee8f71aed9cbdb2ed7a0255f4437f66d44d115fab3bc0af5033273f7b",
    "4e1a7f4a1dd41b5cf524e005907cd010f0951c6d4abc844bd7a39171e857df44",
    "4e5582b112770307eb7ee2432bab4ac23f37c0762b2adf03b2033b2293a10394",
    "4ec9654b87da373127a25d3c77688778e9d1c8641e3695bedc46175656730f12",
    "4fefa767ea785a81353314f18e688ef524fb36706e67a829b1b72d39dac29cde",
    "50261559b80636629fe69d4ee4456b9a8f8154a348925babbc3166d4d5302a6c",
    "503222f702246c9fcdc50bd1e1e806274807b49ca7747d3127d44aa7ca65ca22",
    "507a9c1bbc84afc0c5ecc4031892aa871c51a58c5330a99b65c3e86f93c24b43",
    "52ffecf88835cb05017204a23912dcf90165efc563f9c5e36be779cc71c2b06a",
    "5309796281741112b307e7e4b361e20b1df7afde27ede07ffe0f6eba257f2dbd",
    "53bf1922848fd91eabd78363149fbdd9dcadefc83fa569b42a5ac8288e28ef55",
    "53c3a22c52d8299852e7f8313ffdc987217347fbffdab41c43c9c76e7850c9e9",
    "53c9ef0f3e8d3c28ae606537fc32a7a39a9f792c732fb199343d29745b23f4d1",
    "53ca53d3e948706cd267695dcc020cdc4bb6651302740d5eec7f832057021d11",
    "584d7b836a7813cb251936457ec3193a3ddae34d2d1d59aef7e7bfc6cd2184d6",
    "589888a1af955213c76f330dd896b6a439219cc2e8647a368b9d4ab9616385fc",
    "5944440444b95c9163b24674380504958d7ce0bbe3c1b32d449d204d181d4913",
    "5ad3d45803014136a8a5d874e1f59e53b850be8ab0fc12e55cb00c5324a070df",
    "5b53a4ab63cb25f84ff9e2dd0d78ca1a87515c1432ebb50092fdb691ece852f6",
    "5bec44c09d9a4f606018d414d4bebadc5c37a83c4c4a1a01df253670961d9e5a",
    "5d45b41165b5eee8a6f24de293424f742cd00599cc40b246fc721be72acf6bc3",
    "5e03cdb618b99a42ada9b365f641e6946179c3694e90fa176854af419e55025e",
    "5ea2cc2b65fca3110716c05d10c99859323d26f84d825f8378677d07dc3fc21a",
    "628d62e76373578c82115de1d92f5035605657b514db505c2e233b589d4da220",
    "65c343548592866c583d82836c318337ae62fedae829890363e28c1863757866",
    "6693dd97ae75cc11cca75f590823b5af190099dec3e79ef8266bdd512a8e6a96",
    "6d2f23b6b80b245935d0ae02768fd3b08986a287ef3e9390c39047317e9855e3",
    "6d3b84cfb5c16ee34227400da0ef50ae9a28b17406d3786cb3159bd514b3fb24",
    "6eebe81063766400a5f8869e3dbfb0435f566409101fee02dc8258bcbd999df8",
    "6f6f71afda5d9b234d731fcde1e311a762fdb5bf778759f2b1d6ffc98fafb218",
    "71458d4feddf17ec72ceb8341df0a70ff9b4ff7a5bf08dad8601b224d9ad9eda",
    "718762a633eaffa3d588faa5b53fa600d53870bd79be17ec802fc25f0396acc6",
    "73cc9e1c23291c400c192aa892f46b86066e68fca6fdef1f758ad75940e14224",
    "7429dab9675b212a5646bb55659275d77ca6bba67dd8c0dbf4def40cf4718374",
    "79d6fa8192122edce4865e2e160212f38bcf1b4849d5c0ea8a5d6069864df4ef",
    "7a48c194351e33d07293ca50ed345d599d014a637b7e8c25412d0702ffe33196",
    "7ac88c81760a1c25814c5a3bd2959f1f876e957b4741958de4b13dd5407f0d87",
    "7ad41cae2da0a1eac6a4ede5c91791fcd8a0a3730667e07b1bc89c5c72e307c3",
    "7b88aaed14b4f28c16dbf71e55892cd0befd3440de8e2c22757fe23e2d95697d",
    "7eb49d1717ce5ad25543ff92bed586a1ab21da05dd6bbb807204bdd63fda3b6a",
    "7fb120a3dc0d54c872d092d9157477b2500845a8806c0368b2a4f62b8d412a3f",
    "80b684449c067a706f8a41aeb0b84355b27b77d59445f167cb844b012d93c584",
    "826990d3b750dc69c3f8c7205643936e76c69acf40a17d5b38d625e78000b95e",
    "87a1fc39a6b699469deab482c0407a1d897d34d4acb0b867ddf2e25ce8fce817",
    "884d6d97e40af90646e3161248240c39b53029ed109de4b070e262fce59d1c50",
    "88a7100e3045095da2120105779289ee9eafd8cf7b87f028ae858c83bb01820f",
    "897accd31927e843a4c50c885235df89b03f3c3820a571c9be3454746b396338",
    "8a6e86eac227daeda7b7a6365450815df13c430fa592d3c4536359a812f6f087",
    "8c00d464bf6912285e3b808540393f026d19c22da64f35ccb3d255686d1a5d5a",
    "8c72c6c159c86ae19b8b64658352363cf865c66b4f8389822d78ed56c285a867",
    "8cb0d5a1feb3175a8d93ee28db2c64d1e2375b4a2f4dcd62e19d931a8c9f27a8",
    "8cb231375350651d4ae4388c311c63973b8869ffe0977016ad7b49a6f9c83c78",
    "8f1986f82b1413859dc648e029b635b02442d5dab6cce88f4f14ce20488cfc1c",
    "8fa2a97189f3f94498afc17d9a7851e5cac6d91aea4ce25bdcbc7d04f832267a",
    "900b5103c06a5592f59ae8f1d9d0b6601fe66f60aa4e94ffdd8a02c63c59695e",
    "9189bca873dd0d61d0be437197b0e7ecf966c5c23c82703349bc57c44d6e2bb9",
    "920bf78f17d281cf4ad4024a7de029892192df242929e82054bcba3751769ee4",
    "933121c3edcda688989f9d2f1228068ef27f027714f32fbd4123cefbdbf9c413",
    "978048621f6bd6f9b7d1b7b505f47b06afc874f427104d59b889eba582273180",
    "981516e903ca4a62cbc1017096a6d5fe9fe6381a16dd21c1400e2cc038178a0c",
    "98b2ee6c1fcd01fc450563434e4b28498bffcbc06ede43d8fb24993475df7e72",
    "99c52aab0053df567885691e6109f6ed8815a081356f8fd907daa93e16a6c4a8",
    "9f14af7eb69cb8bd577a1ba4c45268842820ff1c6589764debcfc6ea8ec920c9",
    "9f5c11bbf3ed6e1555f6919e33ece48d4b5159262c9007fe3a7fa5df269681c9",
    "9fff33f0e844b9f4a0d7736df8f5fbe1304217a2d7a160ef394d14aa0b385246",
    "a0d13f2d99ab4b651e29488db8725fc586ccd6b2ecfd82406ba35d65c3cd0b65",
    "a167cde798921da2aff67bbef2b38e5e4356cfa8eafe7a54ae62123aadf23cff",
    "a37c2d0340105f1c30b29481d7f5754fffc891ebfbeec29ad23ca37594d126aa",
    "a456a80076690d9853c911145903c352bcb671d382cb80182786d917172adefb",
    "a549571b923528b2f45a7aa0df37808b319dc7bde12c95d786a21e27a97bb868",
    "a78f233dac87744298f962065f52b95e410700e5af50a078e550de3a91411306",
    "a96a87981bf078bfb42721e3c53d961797a267f220fdbb26c6cedb2a2b55dbaa",
    "aba6685040715db07433b9ab5c6508f832510ba5ab8c126ab6889c0cf6a06a9d",
    "ac6d8bd1cb7516d717080502a87f04f28846218f6ae824d73318cf95d044bf3b",
    "ad6d78cf57ae164f3d6f538b987bb8e2f609be03224f36513253c42757bc710b",
    "afad12098556d5fe4b79d6bd2f839518ce6e0d2ecc4a4f4cd5e2a3816a5bbbb3",
    "b11466030d4510e7b087ad1d2bf8107a6bd1166abdd5322a8dd943b4cb2b4977",
    "b16478d1ff37a0ca9f6e710bb4f3c8817d74f51a0bf53176219de4cb5cd1717b",
    "b2c69caa307307c5a5976e1ccc313d235c9c4210ab50d8365203ff062c2ca5f4",
    "b2c72499c118a868b31ad1f4e721ab8fb7fa748989e58a7d3ab2371905c53496",
    "b6482068ef47a92071826c075e56b7ed8df9e0a3de0ef269b524e8a04d477d1f",
    "b735cf4a9ef3144c9928929cee9df96052abc05f46f63bf8dbc733f2cf1e95c0",
    "b8b7389d41c6288a5f85ff608f18886856ba86a3f3662a5936e311d90cdc5c9e",
    "b9af7a05fa462cb2f6d3b350d4c45c0023c05f5aa3f7f39221f471bbf217860f",
    "ba552f54bf9e8080deac09082b16a8a08ebe7387d95befddf3e006c34204aecc",
    "ba5fd902082ae67dbefb28748593470676ecc81b3206eac55a921f31db4a6883",
    "ba6ba0ee6651440fc3947e58f901b4e26a0447224f9e83197a30fe1c3db8d1ac",
    "baa8bb69432c2ce607701fc573533a95486429cdc2d6c39c83caed1b1bbd629a",
    "baf25f35692b63d019ef7237b38a8dbd9dc998482bb0ae577ee380420182401e",
    "bb8b007f0b8f8bf20a10e1cef05adea04a252f087c76f0b56f94ec1a58f629c8",
    "bc42f40d2c888f87ba8978736f76a95064322af675b89a21375c354857c4ae80",
    "bd219d4fc1ad0a02abf84b374decd7dd18acf70c966b175a3da5d0fcef8cdbe5",
    "bd5c48cb8eeadf9bc089c6f53ce27453d9f767112e4ab366cafa4203a63857f7",
    "bf318cc3eb7e292b7df82e7781078ba7dd67e71b8fa19cdae2910a94aca5a493",
    "bf6a7b4001db14b8c7b5e911aed71cc2403d8ff8a377f8dd00771a61838ef84f",
    "bfa2e7a9818b2abca6ba94678d61826a6a39a5eb0a909ca2b115d9012665ba58",
    "c02d6fbc43100b79042ead82c371d0b8ab7ce36ef3ab3622558a0dc03ceb5555",
    "c047e962b3b30390ee3974fee9a3eb6454f83f17df510f4674e89b53025f259e",
    "c082231b7c7a4e3efeb74d41d0985bd2eb47322a1f881f80752739241bca5c3f",
    "c08f5cbfb9bff0e8bc3c7738bb3312d289c579d29138396a4015f1dc820839ff",
    "c5e24d7b17d72a5de2ee8b89ce710341e6ef4e25f4efd7cc1eface06b17a4fee",
    "c60522ff89f903c1911951d6bdcda366c9f758117036ab03154906422954d7f8",
    "c680dd03234afd30c111be703c14d24e71ef9da619c4f09c202e6c17835a4324",
    "c795271e6b7412441c7b4807a4a0f7c2692bc88eae6dfe1144cf91743ebb2562",
    "c7be0611df481fe3f4c62d5a817a732cdc26c33cdff199fe1eecb316e4f9068a",
    "c91c3cb7ae796f49a482fa2c41281e4b71fc09d3e0d242bb0c2f0999ea66d7e0",
    "c91db101126c030b5d46d628fd59a69317b448c8786755296023675dc37bb667",
    "c9a18d482f179fac988dba610c21588eb22df0f8f47756ffcee436bf50c13230",
    "cae4badc52105f4db26528387853af652928b8e4967cee4a3d9164e6d5f669b0",
    "cddff36a7acc89dcee355c672a2a106110947ec9ce54163e5f72515726c31b1c",
    "cde782bf11ed9a6984635dd93e3068fdefedfb689f998429672a8c82bfb8efdf",
    "cee42936b1143a4bed645dafcd309b8c12837ee615904c08b83ac16608206494",
    "cfb36fd455ec39f8aba00e90c76308929585251a193d1fcb468f25b7b79f38e1",
    "cfbd69c762cce493407e048b8522403e7a2a5bde1d05f98dbfcb73960cac11a4",
    "d06a843e6b2551aa04c2228c1b8e146bb4b579fe31e7b21e0646bdba7850c6cf",
    "d0a993a5a095ab20eeddaf232062ef1a6fc8ac50962ae235eb42ff126770d4de",
    "d15183a839c57ae3678aa86afc569e87ff247632380984832693a6931f589335",
    "d19c37a80187dc1a693d0fd8b6aefaadcaf9406b52fbbe108898db8876c33310",
    "d1b4b3af9a88f683da16068d116476c425528ccc3de42e95971702b010686251",
    "d2c9917e8d2d68df647fc6e70047c1474ed41e66a10d8aa35e3f5a4d79e8998d",
    "d350e566dd14006db903d06eec8769285c0bd4a5328bf0ed85620f29a25675bc",
    "d44e7b1fe77d24efc964814e7efddc2561887c21dcf9718202c2e6442631bd22",
    "d65775355b33b59f171e09e836516e0919a2dd199d42a9dddc5b367f6e072677",
    "d6653037518b12495ab1d03c343ed828237ec6ece436e217f25fd8f84fa5ea0a",
    "d74d0bea53de52b071da7d9bd129286787a9879075b35e08fed37522eef46c5c",
    "d7c49ac32db0605032804e1578693cc54752347d14de3d0fa60c9b5b89bbdf4a",
    "d9d5fc07c86e2f1ed7e1565e17c3110760f133b15a8a857296531949b6d546b0",
    "e06e20fdd52534c9d91223343d2564e08aefac5389a2af3ba80a4c37cf4eb4da",
    "e0adba2c6ea7b666bd0d567a790fe46eda233a2c552d4b9784d217b0210e54fe",
    "e1c1d98c76621a56cdd1e7e27ce67ab6977f084f115188536ca76142fdd74723",
    "e29eee707cb708b1067408a0ea36841d13f98e1a8660123ac58b587275935a33",
    "e41b39650d4b659e42d3a767d9c69460d8e70fb01707f8b5b31c085cfe4ea88e",
    "e7e8a25ccb74d8313e852533241fc567d6dee5e983f7ae8953663f5faa767a93",
    "e8a879fff37bc7ba5f92aa5c94cf2bb8cbef7943dd3074b371d9817883fa7a8d",
    "e8bc7ae63bd7ddb3f4ec22b4a9eb513477133f7764026d37dae144955bc444d8",
    "ea44109a9e8f78b7d8c95bac349e754d79059e20bd1643684ac1fe26cbe671c5",
    "eacfc44405a7e2f388aa6694fa1f8c95cccbe8fd30a75c991c413f67db3da3a5",
    "ebd7b7688486cc7c224dfed9b2e77240a790b9fdb0b4079c8111ba795bd6a424",
    "ed2f0947e935ec60e6aec9ed2ea24d4b0dcda5480ed1b958536895767241e580",
    "ed7cc43f33d6840b016535d97fe4cd0e805ed7982a391e85627959785a9cdc71",
    "ede8fb79d798be49c21103c9b98c75734c059a1b98fcd519e8e8cdfa6e357b35",
    "f0e9a0a70a168ab2b6ec0088768900528deca84e99c8041cf7ea83856638e7d4",
    "f12199c41b04c0c3651fd87eb36ce652128b88f06cde76ad6df2e4fa4008107c",
    "f2c26af03482439004103302fa0e14532cee9e62cd1977c4da50fa3538cd8b7f",
    "f4bb97a7ba64ec6d616d95f4decd52bbc44f04cf08d3969ad0d6d775ade1b1a3",
    "f51980e74decf06218e7673310caba953326447b0b7af7811a63dcb0e25e61e9",
    "f521c26173df63878c803eb6204ac9afd7532d14609c53f8bf5236ba69af2919",
    "f5e843f363e0d730334185c0f5e52d53eb68ae35024a18df88dd6b34a120757b",
    "f6a7403acd7242e97479d7d1faf54a139049a81cbdc4de7985126cae88b69616",
    "f7914f54c37ac5e78484310eace656813ad241e2be952bf395b725b6d326996f",
    "f7dc38b5f33d09b776d8844bec1624465e51e930165247cbca4abb16c6999323",
    "f91690377eeb6463f3197fec8611643189bcb9f475556ddcd99c3ab177c77535",
    "f93561d1caceafff49a8adb11e33d3e87307ab309f8123314681cd5a2d31c7ad",
    "f9a03ba2e541bea973f1133d7b203c0189f59862149875698492b5c52ec48f77",
    "fe863b95bb1af6d345a12d9729e69120369f7ed6dc1262bf0aa7d29496cf7b2e",
})


def _b58decode(s):
    n = 0
    for c in s:
        n = n * 58 + _B58.index(c)
    body = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\0" * (len(s) - len(s.lstrip("1"))) + body


def _b58encode(b):
    n = int.from_bytes(b, "big")
    s = ""
    while n:
        n, r = divmod(n, 58)
        s = _B58[r] + s
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + s


def _b64decode(s):
    s = s.strip()
    try:
        return base64.b64decode(s + "=" * ((4 - len(s) % 4) % 4))
    except Exception:
        return b""


def _sha(s):
    return hashlib.sha256(s.lower().encode("utf-8")).hexdigest()


def _fixture_strings(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _fixture_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _fixture_strings(v)
    elif isinstance(obj, str):
        yield obj


def test_fixture_addresses_are_synthetic_fake_prefixed():
    """Every base58 address (32 bytes) or signature (64 bytes) stored in tests/fixtures starts with 'Fake',
    except the allowlisted public program IDs."""
    bad = []
    for f in sorted((ROOT / "tests" / "fixtures").glob("*.json")):
        obj = json.loads(f.read_text(encoding="utf-8"))
        for s in _fixture_strings(obj):
            if not (32 <= len(s) <= 90) or any(c not in _B58 for c in s):
                continue
            if len(_b58decode(s)) not in (32, 64):
                continue
            if s.startswith("Fake") or s in PUBLIC_PROGRAM_IDS:
                continue
            bad.append(f"{f.name}:{s[:6]}…")
    assert bad == []


def _embedded_blobs(text):
    """Decoded 'Program data:' / 'Program return:' payloads (base64) and raw instruction 'data' (base58)."""
    out = []
    for b in re.findall(r"Program (?:data|return): (?:\S+ )?([A-Za-z0-9+/=]{40,})", text):
        out.append(_b64decode(b))
    for b in re.findall(r'"data":\s*"([1-9A-HJ-NP-Za-km-z]{20,})"', text):
        out.append(_b58decode(b))
    return out


def test_repo_has_no_denylisted_names_or_addresses():
    """No tracked text file (and no encoded blob inside it) contains a forbidden name or real address."""
    hits = []
    skip_dirs = {".git", ".venv", "venv", "output", "__pycache__"}
    for f in sorted(ROOT.rglob("*")):
        if not f.is_file() or skip_dirs & set(f.relative_to(ROOT).parts):
            continue
        if f.suffix.lower() in {".png", ".jpg", ".gif", ".ico", ".pyc", ".db", ".sqlite"}:
            continue
        text = f.read_text(encoding="utf-8", errors="ignore")
        rel = f.relative_to(ROOT).as_posix()
        for tok in re.findall(r"[A-Za-z0-9_]+", text):
            if _sha(tok) in DENY_NAME_SHA256 or _sha(tok) in DENY_ADDRESS_SHA256:
                hits.append(f"{rel}:text:{tok[:4]}…")
        for raw in _embedded_blobs(text):
            for i in range(0, max(0, len(raw) - 31)):
                if _sha(_b58encode(raw[i:i + 32])) in DENY_ADDRESS_SHA256:
                    hits.append(f"{rel}:blob-pubkey")
                if i + 64 <= len(raw) and _sha(_b58encode(raw[i:i + 64])) in DENY_ADDRESS_SHA256:
                    hits.append(f"{rel}:blob-signature")
            for tok in re.findall(rb"[A-Za-z0-9_]+", raw):
                if _sha(tok.decode()) in DENY_NAME_SHA256:
                    hits.append(f"{rel}:blob-text")
    assert hits == []
