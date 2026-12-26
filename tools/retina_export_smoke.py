"""Exercise both standalone ophthalmology reports with synthetic assets and an offline Edge tab."""
import argparse
import base64
import re
import tempfile
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "vghks_bot" / "static"
DATES = ["2024-01-01", "2024-01-29", "2024-03-11"]
WEEKS = ["0 週", "4 週", "10 週"]
JPEG_URL = "http://retina.test/photo?access=PRIVATE_TOKEN"


def _jpeg_fixture(page):
    """An ordinary JPEG, its private metadata, and an EXIF-rotated variant."""
    raw = base64.b64decode(page.evaluate("""() => {
        const canvas=document.createElement("canvas"), ctx=canvas.getContext("2d");
        ctx.fillStyle="white";
        ctx.fillRect(0,0,300,150);
        ctx.fillStyle="#235950";
        ctx.font="24px sans-serif";
        ctx.fillText("DEMO 123",130,100);
        return canvas.toDataURL("image/jpeg",.91).split(",")[1];
    }"""))
    assert raw.startswith(b"\xff\xd8") and raw.endswith(b"\xff\xd9")
    # Keep the original coding tables, frame, scan and EOI as the reference.
    pos = 2
    while 0xE0 <= raw[pos+1] <= 0xEF or raw[pos+1] == 0xFE:
        pos += 2 + int.from_bytes(raw[pos+2:pos+4], "big")
    clean = raw[:2] + raw[pos:]

    def segment(marker, payload):
        return bytes([0xFF, marker]) + (len(payload)+2).to_bytes(2, "big") + payload

    # The embedded EOI bytes are part of metadata and must not end the image.
    metadata = (segment(0xE0, b"JFIF\0\x01\x01\0\0\x01\0\x01\0\0") +
                segment(0xE1, b"http://ns.adobe.com/xap/1.0/\0PRIVATE_XMP") +
                segment(0xED, b"PRIVATE_APP13\xff\xd9") + segment(0xFE, b"PRIVATE_COMMENT"))
    tagged = clean[:2] + metadata + clean[2:] + b"PRIVATE_TRAILER"
    exif = b"Exif\0\0II*\0\x08\0\0\0\x01\0\x12\x01\x03\0\x01\0\0\0\x06\0\0\0\0\0\0\0"
    rotated = clean[:2] + segment(0xE1, exif) + clean[2:] + b"PRIVATE_TRAILER"
    # JFIF has priority over component IDs. Removing it would turn YCbCr into RGB.
    unusual = bytearray(tagged)
    frame = tagged.index(b"\xff\xc0")
    scan = tagged.index(b"\xff\xda")
    for i, channel in enumerate(b"RGB"):
        unusual[frame+10+3*i] = unusual[scan+5+2*i] = channel
    return clean, tagged, rotated, bytes(unusual)


def _check_webp(data):
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    assert len(data) == int.from_bytes(data[4:8], "little") + 8
    pos = 12
    chunks = []
    while pos < len(data):
        kind = data[pos:pos+4]
        size = int.from_bytes(data[pos+4:pos+8], "little")
        if kind == b"VP8L":
            assert data[pos+8] == 0x2F
        chunks.append(kind)
        pos += 8 + size + size % 2
    assert pos == len(data) and chunks.count(b"VP8L") == 1
    assert set(chunks) <= {b"VP8X", b"ICCP", b"VP8L"}


def _embedded(download, *, jpeg=None, webp=0, png=0):
    """Verify the wire format, including every PDF page, without trusting the MIME label."""
    html = download.path().read_bytes()
    assert b"PRIVATE_" not in html and b"blob:" not in html
    images = re.findall(rb'<img src="data:image/(\w+);base64,([^"]+)"', html)
    assert len(images) == html.count(b'<img src=') == webp + png + int(jpeg is not None)
    stored = {"jpeg": [], "webp": [], "png": []}
    for mime, data in images:
        content = base64.b64decode(data, validate=True)
        assert b"PRIVATE_" not in content
        stored[mime.decode()].append(content)
    assert len(stored["webp"]) == webp and len(stored["png"]) == png
    for data in stored["webp"]:
        _check_webp(data)
    assert all(data.startswith(b"\x89PNG\r\n\x1a\n") for data in stored["png"])
    # Exact encoded-byte identity proves the scanner data was not recompressed.
    assert stored["jpeg"] == ([jpeg] if jpeg else [])
    return stored


def _dual_dates(page):
    """Timeline, date picker and actual date values refer to the same three visits."""
    expect(page.locator("#timeline article h2 button > span")).to_have_text(WEEKS)
    expect(page.locator("#timeline article h2 button > small")).to_have_text(DATES)
    options = page.get_by_label("趨勢圖日期").locator("option")
    expect(options).to_have_text([f"{day} · {week}" for day, week in zip(DATES, WEEKS, strict=True)])
    assert options.evaluate_all("items=>items.map(item=>item.value)") == DATES


def _load_export(page, *scripts):
    page.goto("http://retina.test/")
    page.add_style_tag(path=STATIC / "palette.css")
    page.add_style_tag(path=STATIC / "retina-shell.css")
    for script in ("clinical-ui.js", "clinical-image-viewer.js", "clinical-export.js", *scripts):
        page.add_script_tag(path=STATIC / script)


def _mount(page):
    _load_export(page, "retina-trend.js", "retina-export.js")
    page.evaluate("""async () => {
        // The first masked image must span several base64 chunks.
        const canvas = document.createElement("canvas");
        canvas.width = 1500;
        canvas.height = 1000;
        const ctx = canvas.getContext("2d");
        const noise = ctx.createImageData(canvas.width, canvas.height);
        for (let i=0; i<noise.data.length; i+=65536)
            crypto.getRandomValues(noise.data.subarray(i,i+65536));
        for (let i=3; i<noise.data.length; i+=4) noise.data[i] = 255;
        ctx.putImageData(noise,0,0);
        ctx.fillStyle = "white";
        ctx.fillRect(1100,130,20,20);
        const png = await new Promise(resolve=>canvas.toBlob(resolve));
        const url = URL.createObjectURL(new Blob([png,"PRIVATE_METADATA"],{type:"image/png"}));
        const image = {id:"image",eye:"OD",mime:"image/png",url,metrics:[]};
        // Content recognition must win even when the record incorrectly says PNG.
        const jpeg = {...image,id:"jpeg",url:location.origin+"/photo?access=PRIVATE_TOKEN"};
        const rotated = {...jpeg,id:"rotated",mime:"image/jpeg",url:jpeg.url+"&rotate=6"};
        const unusual = {...jpeg,id:"unusual",mime:"image/jpeg",url:jpeg.url+"&rgb=1"};
        const pdf = {...image,id:"pdf",eye:"OU",mime:"application/pdf",
                     url:location.origin+"/asset?access=PRIVATE_TOKEN"};
        const report = {name:"PRIVATE_OTHER",images:[image,jpeg,rotated,unusual,pdf,pdf],text:"PRIVATE_TEXT"};
        const va = {id:"va",eye:"OD",va:"0.4",vacc:"0.6"};
        const extra = {id:"extra",eye:"",va:"CF",vacc:"PRIVATE_TEXT"};
        const date = "2024-03-12";
        const event = {id:"injection",date,eye:"OU",drug:"E2",note:"PRIVATE_NOTE",warning:"PRIVATE_WARNING"};
        const prior = {id:"prior",date:"2024-02-13",eye:"OD",drug:"V"};
        const skipped = {...prior,id:"skip",excluded:true,eye:"OU"};
        const view = {mrn:"PRIVATE_MRN",soap:{text:"PRIVATE_SOAP"},events:[event,prior,skipped],
                      dates:[{date:"2024-01-01",acuity:[{...va,id:"unselected"}],reports:[]},
                             {date,acuity:[va,extra],reports:[report]}]};
        // Fail if a synchronous data URL or an entire report string is created.
        HTMLCanvasElement.prototype.toDataURL = ()=>{throw Error("unbounded data URL");};
        const create = URL.createObjectURL.bind(URL);
        URL.createObjectURL = blob=>{
            if (blob.type.startsWith("text/html")) window.report = blob;
            return create(blob);
        };
        const outer = Object.getOwnPropertyDescriptor(Element.prototype,"outerHTML");
        Object.defineProperty(Element.prototype,"outerHTML",{get(){
            if(this.querySelector('img[src^="data:"]')) throw Error("embedded image in DOM");
            return outer.get.call(this);
        }});
        window.start = (images,acuity=["va","extra"],events=["injection"])=>{
            // Even an older caller's explicit clinical baseline must not affect the report.
            const pick = {images,acuity,events,origin:"2024-02-20"};
            window.report = null;
            window.done = RetinaExport.prepare(view,pick);
        };
    }""")


def _mask(page, left):
    canvas = page.locator(".r-proof canvas")
    box = canvas.bounding_box()
    x, y = box["x"] + box["width"] * left, box["y"] + box["height"] * .1
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + box["width"] * .08, y + box["height"] * .08)
    page.mouse.up()


def _codecs(page, jpeg):
    """Unmasked JPEG is copied without metadata. Rotations and edits require pixels."""
    dialog = page.locator(".r-proof")

    def save():
        with page.expect_download() as download:
            dialog.locator(".r-strong").click()
        page.evaluate("() => window.done")
        return download.value

    page.evaluate("start(['jpeg','rotated','unusual'])")
    _embedded(save(), jpeg=jpeg, webp=2)
    assert page.evaluate("""async ()=>{
        const doc=new DOMParser().parseFromString(await report.text(),"text/html");
        return Promise.all([...doc.images].map(async node=>{
            const img=new Image();
            img.src=node.src;
            await img.decode();
            return [img.naturalWidth,img.naturalHeight];
        }));
    }""") == [[300, 150], [150, 300], [300, 150]]

    page.evaluate("start(['jpeg'])")
    dialog.get_by_role("button", name="遮蔽影像").click()
    expect(dialog.get_by_role("status")).to_contain_text("拖曳")
    _mask(page, .1)
    masked = save()
    stored = _embedded(masked, webp=1)
    scan = jpeg[jpeg.index(b"\xff\xda"):-2]
    assert scan not in stored["webp"][0] and base64.b64encode(jpeg) not in masked.path().read_bytes()
    assert page.evaluate("""async ()=>{
        const doc=new DOMParser().parseFromString(await report.text(),"text/html");
        const img=new Image();
        img.src=doc.images[0].src;
        await img.decode();
        const ctx=document.createElement("canvas").getContext("2d");
        ctx.drawImage(img,0,0);
        return [42,90].map(x=>ctx.getImageData(x,21,1,1).data.join());
    }""") == ["17,17,17,255", "255,255,255,255"]

    # A redirect must not change the attachment, especially after placing a mask.
    for mask in (False, True):
        page.evaluate("start(['jpeg'])")
        if mask:
            dialog.get_by_role("button", name="遮蔽影像").click()
            expect(dialog.get_by_role("status")).to_contain_text("拖曳")
            _mask(page, .1)
        page.route(JPEG_URL, lambda route: route.fulfill(
            status=302, headers={"Location": JPEG_URL+"&rotate=6"}), times=1)
        dialog.locator(".r-strong").click()
        expect(dialog.get_by_role("status")).to_contain_text("無法載入")
        assert page.evaluate("report===null")
        dialog.get_by_role("button", name="關閉").click()
        page.evaluate("() => window.done")

    # An unsupported canvas encoder may produce PNG. A lossy VP8 stream
    # advertised as WebP must be discarded and encoded from the canvas again.
    for mode in ("unsupported", "lossy"):
        page.evaluate("""mode=>{
            const proto=HTMLCanvasElement.prototype;
            const encode=window.originalEncoder=proto.toBlob;
            window.attempts=[];
            proto.toBlob=function(callback,type,quality){
                attempts.push([type,quality]);
                if(type!=="image/webp") return encode.call(this,callback,type,quality);
                if(mode==="unsupported") return encode.call(this,callback,"image/png");
                return encode.call(this,callback,"image/webp",.5);
            };
            start(["rotated"]);
        }""", mode)
        try:
            _embedded(save(), png=1)
            attempts = page.evaluate("attempts")
            assert attempts[0] == ["image/webp", 1]
            if mode == "lossy":
                assert attempts[-1][0] == "image/png"
        finally:
            page.evaluate("() => { HTMLCanvasElement.prototype.toBlob=originalEncoder; }")


def _relative(page, download, images):
    """Open a copy from disk, without a server, the parent application or any network resources."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "case.html"
        download.save_as(path)
        html = path.read_text(encoding="utf8")
        assert "PRIVATE_" not in html and "2024-" not in html
        view = page.context.browser.new_page(offline=True, service_workers="block")
        failures = []
        view.on("pageerror", lambda exc: failures.append(str(exc)))
        view.on("request", lambda req: failures.append(req.resource_type) if req.url != path.as_uri() else None)
        view.set_default_timeout(5000)
        try:
            view.goto(path.as_uri())
            weeks = ["0 週"] if images else ["0 週", "4 週"]
            expect(view.locator("main > header")).to_contain_text("首個選取日為第 0 週")
            expect(view.locator("h2 span")).to_have_text(weeks)
            assert view.locator("article").evaluate_all("rows=>rows.map(r=>Number(r.dataset.day))") == (
                [0] if images else [0, 28])
            view.get_by_role("tab", name="趨勢圖").click()
            expect(view.locator(".tr-caption")).to_contain_text("0 週")
            expect(view.locator(".tr-navigation option")).to_have_text(weeks)
            expect(view.locator(".tr-navigation select")).to_have_value("0 週")
            expect(view.locator(".tr-ivi")).to_have_count(len(weeks))
            if not images:
                expect(view.locator("div.tr-ivi-detail")).to_have_text("Vabysmo OD")
            view.locator(".tr-ivi").last.click()
            expect(view.locator(".tr-navigation select")).to_have_value(weeks[-1])
            expect(view.locator("div.tr-ivi-detail")).to_have_text("Eylea 2 mg OU ⚠")
            expect(view.locator("button.tr-ivi-detail")).to_have_count(0)
            expect(view.locator('.tr-point[data-metric="CST"]')).to_have_count(0)
            if images:
                expect(view.locator('.tr-point[data-metric="VA"]')).to_have_count(1)
                view.locator(".tr-exam").click()
                viewer = view.locator(".paper-viewer[open]")
                expect(viewer.locator("strong")).to_contain_text("0 週")
                expect(viewer.locator("img")).to_be_visible()
                view.keyboard.press("ArrowRight")
                expect(viewer.locator("strong")).to_contain_text("第 1 頁")
                viewer.get_by_role("button", name="下一張").click()
                expect(viewer.locator("strong")).to_contain_text("第 2 頁")
                viewer.get_by_role("button", name="關閉").click()
                expect(view.locator("#timeline img")).to_have_count(3)
            else:
                expect(view.locator(".tr-exam,.tr-point,.tr-scale")).to_have_count(0)
                expect(view.locator(".tr-units")).to_be_hidden()
            view.get_by_role("tab", name="影像時間軸").click()
            expect(view.locator("#timeline")).to_be_visible()
            assert not failures, failures
        finally:
            view.close()


def _verify(page, pdf_requests):
    dialog = page.get_by_role("dialog", name="匯出研討報告")
    download_button = dialog.get_by_role("button", name="下載單檔網頁")
    dates = dialog.get_by_role("checkbox", name="另外列出實際日期")
    edit = dialog.get_by_role("button", name="遮蔽影像")
    back = page.get_by_role("button", name="上一張")
    forward = page.get_by_role("button", name="下一張")
    select = dialog.get_by_role("combobox", name="選擇遮蔽影像")

    page.evaluate("start(['image','pdf'])")
    dialog.get_by_role("button", name="關閉").click()
    assert page.evaluate("async () => {await done; return report === null;}")

    page.evaluate("start(['image','pdf'])")
    expect(dialog.get_by_role("checkbox")).to_have_count(3)
    for name in ("影像時間軸", "趨勢圖"):
        expect(dialog.get_by_label(name, exact=True)).to_be_checked()
    expect(dates).to_be_checked()
    dates.uncheck()
    expect(dialog.locator("canvas")).to_be_hidden()
    expect(download_button).to_be_enabled()
    with page.expect_download() as direct:
        download_button.click()
    assert direct.value.suggested_filename == "IVI-course.html"
    assert pdf_requests == ["all"], pdf_requests
    _embedded(direct.value, webp=3)
    _relative(page, direct.value, True)
    page.evaluate("""async () => {
        await done;
        const html=await report.text();
        const doc=new DOMParser().parseFromString(html,"text/html");
        if(doc.images.length!==3 || html.includes("PRIVATE_") || html.includes("2024-03-12"))
            throw Error("direct download lost an image or included private text");
        if(atob(doc.images[0].src.split(",")[1]).includes("PRIVATE_METADATA"))
            throw Error("direct download retained original metadata");
    }""")

    # Masks may be added to any image or PDF page, with no per-image confirmation.
    page.evaluate("start(['image','pdf'])")
    expect(dates).to_be_checked()
    dates.uncheck()
    edit.click()
    expect(select).to_be_enabled()
    _mask(page, .1)
    forward.click()
    expect(select).to_be_enabled()
    back.click()
    expect(select).to_be_enabled()
    _mask(page, .5)
    _mask(page, .7)
    dialog.get_by_role("button", name="復原遮蔽").click()
    select.select_option(index=2)
    expect(select).to_be_enabled()
    _mask(page, .1)
    dialog.get_by_text("收合遮蔽工具", exact=True).click()
    expect(dialog.get_by_text("已遮蔽 2 張", exact=True)).to_be_visible()
    with page.expect_download() as download:
        download_button.click()
    assert download.value.suggested_filename == "IVI-course.html"
    assert pdf_requests.count("all") == 2, pdf_requests
    _embedded(download.value, webp=3)
    page.evaluate("() => window.done")
    page.evaluate("""async () => {
        const html = await report.text();
        if (html.includes("PRIVATE_") || html.includes("2024-03-12") || html.includes("blob:"))
            throw Error("unselected details, metadata or URL");
        const doc = new DOMParser().parseFromString(html,"text/html");
        const images = [...doc.images];
        if (doc.querySelectorAll('.images [data-eye="OU"] img').length !== 2)
            throw Error("missing or duplicated shared PDF pages");
        const policy=doc.querySelector('meta[http-equiv="Content-Security-Policy"]').content;
        if (doc.querySelector('script[src],iframe,object,embed,[href],link,form,[onclick],[onload]') ||
            !policy.includes("default-src 'none'") || doc.scripts.length!==1 ||
            !doc.scripts[0].nonce || !policy.includes("script-src 'nonce-"+doc.scripts[0].nonce+"'"))
            throw Error("active or external content");
        if (images.length !== 3 || !images.every(img=>img.src.startsWith("data:image/webp;base64,")))
            throw Error("missing or external image");
        const bytes = atob(images[0].src.split(",")[1]);
        if (bytes.includes("PRIVATE_METADATA") || bytes.length <= 3*1024*1024)
            throw Error("invalid re-encoding or short test image");
        const img = new Image();
        img.src = images[0].src;
        await img.decode();
        const canvas = document.createElement("canvas");
        canvas.width = img.width;
        canvas.height = img.height;
        const ctx = canvas.getContext("2d");
        ctx.drawImage(img,0,0);
        for (const x of [210,810]) {
            const rgba = ctx.getImageData(x,140,1,1).data.join();
            if (rgba !== "17,17,17,255") throw Error("missing redaction");
        }
        if (ctx.getImageData(1110,140,1,1).data.join() !== "255,255,255,255")
            throw Error("failed to undo last mask");
        for (const n of [1,2]) {
            img.src=images[n].src;
            await img.decode();
            ctx.clearRect(0,0,canvas.width,canvas.height);
            ctx.drawImage(img,0,0);
            const pixel=ctx.getImageData(7,7,1,1).data.join();
            if ((pixel==="17,17,17,255") !== (n===2)) throw Error("wrong PDF page masked");
        }
    }""")
    # A missing final frame must not silently export a truncated report.
    page.route("**/*&page=all", lambda route: route.fulfill(
        content_type="application/vnd.vghks.pdf-pages", body=b"\x00\x00\x00\x02\x00"), times=1)
    page.evaluate("start(['pdf'])")
    download_button.click()
    expect(dialog.get_by_role("status")).to_contain_text("無法讀取完整 PDF")
    assert page.evaluate("report===null")
    dialog.get_by_role("button", name="關閉").click()
    page.evaluate("start([],[],['injection','prior'])")
    dates.uncheck()
    with page.expect_download() as events:
        download_button.click()
    _relative(page, events.value, False)
    page.evaluate("start([])")
    dates.uncheck()
    expect(edit).to_have_count(0)
    with page.expect_download():
        download_button.click()
    html = page.evaluate("async () => {await done;return report.text();}")
    assert "Eylea 2 mg" in html and "0.4" in html and "0.6" in html
    assert "OD #2" in html and "距首針 4 週" in html and "距前針 4 週" in html and "OS #1" in html
    assert "2024-02-13" not in html and "Vabysmo" not in html
    assert "<img" not in html and "PRIVATE_" not in html and "2024-03-12" not in html
    page.set_content(html)
    expect(page.locator('.acuity [data-eye=""]')).to_contain_text("CF")
    expect(page.locator(".injection")).to_have_css("background-color", "rgb(255, 237, 170)")


def _print_and_jump(page):
    """Both offline reports print the chosen chart window with the selected timeline."""
    for months in (6, 12, 18):
        expect(page.get_by_role("button", name=f"顯示最近 {months} 個月", exact=True)).to_be_visible()
    dates = page.get_by_label("趨勢圖日期")
    dates.select_option(index=dates.locator("option").count() - 1)
    page.get_by_role("button", name="放大時間軸").click()
    page.locator(".ctw-pan").press("End")
    shown = page.locator(".ctw-range").inner_text()
    page.evaluate("""() => window.addEventListener('beforeprint', () => {
        const plot = document.querySelector('.ctw-scroll + svg');
        window.proof = {range:document.querySelector('#chart > strong')?.textContent,
                        offset:plot?.viewBox.baseVal.x, width:plot?.getAttribute('width')};
    }, {once:true})""")
    assert page.pdf(format="A4", print_background=True).startswith(b"%PDF-")
    proof = page.evaluate("window.proof")
    assert shown in proof["range"] and proof["offset"] > 0 and proof["width"] == "100%"
    expect(page.locator(".ctw-scroll")).to_be_visible()
    expect(page.locator(".ctw-range")).to_have_text(shown)
    page.emulate_media(media="print")
    expect(page.locator("#timeline")).to_be_visible()
    expect(page.locator("#chart")).to_be_visible()
    expect(page.locator(".ctw-aside")).to_be_hidden()
    expect(page.locator(".ctw-toolbar")).to_be_hidden()
    page.emulate_media(media="null")
    page.get_by_role("button", name="查看當日時間軸").click()
    expect(page.locator("#timeline article").last).to_be_focused()
    page.get_by_role("tab", name="影像時間軸").press("ArrowRight")
    expect(page.locator(".ctw-range")).to_have_text(shown)
    page.get_by_role("tab", name="趨勢圖").press("Home")
    expect(page.locator("#timeline")).to_be_visible()


def _trend(page, preview):
    timeline = page.get_by_role("tab", name="影像時間軸")
    chart = page.get_by_role("tab", name="趨勢圖")
    expect(timeline).to_have_attribute("aria-selected", "true")
    chart.click()
    expect(page.locator("#timeline")).to_be_hidden()
    # The portable chart is limited to the selection, even for visits older than 18 months.
    expect(page.locator(".tr-ranges")).to_have_count(0)
    expect(page.locator(".ctw-controls button", has_text="全期")).to_have_attribute("aria-pressed", "true")
    expect(page.locator(".tr-edges button")).to_have_count(0)
    expect(page.locator(".tr-ivi")).to_have_count(6)
    expect(page.locator(".tr-exam")).to_have_count(3)
    expect(page.locator('.tr-point[data-metric="VA"]')).to_have_count(6)
    expect(page.locator('.tr-point[data-metric="CST"]')).to_have_count(6)
    expect(page.locator('#timeline [data-zone="ParaSuperior"]')).to_have_count(6)
    expect(page.locator('#timeline [data-zone="PeriNasal"]')).to_have_count(6)
    expect(page.locator('.tr-point[data-metric="ParaSuperior"]')).to_have_count(6)
    expect(page.locator('.tr-point[data-metric="PeriNasal"]')).to_have_count(0)
    expect(page.locator('.tr-zones input:checked')).to_have_count(1)
    page.get_by_role("checkbox", name="外圈鼻側").check()
    expect(page.locator('.tr-point[data-metric="PeriNasal"]')).to_have_count(6)
    expect(page.locator('.tr-point[data-eye="OD"] circle:not(.tr-hit)').first).to_have_css("fill", "rgb(9, 112, 91)")
    expect(page.locator('.tr-point[data-eye="OS"] rect').first).to_have_css("fill", "rgb(47, 96, 174)")
    expect(page.locator(".tr-axis .tr-reference")).to_have_text("300")
    expect(page.locator(".paper-eyes button[aria-pressed=true]")).to_have_css("background-color", "rgb(38, 56, 80)")
    expect(page.locator(".tr-caption")).to_contain_text("2024-01-01")
    _dual_dates(page)
    expect(page.locator(".tr-navigation select")).to_have_value(DATES[0])
    expect(page.locator(".tr-detail")).to_contain_text("Eylea 2 mg OD")
    markers = page.locator(".tr-exam").evaluate_all(
        "items=>items.map(node=>[node.dataset.date,node.getBoundingClientRect().left])")
    assert [day for day, _ in markers] == DATES
    assert markers[0][1] < markers[1][1] < markers[2][1]
    expect(page.locator(".tr-detail button.tr-ivi-detail")).to_have_count(0)
    if preview:
        build = STATIC.parents[1] / ".build"
        build.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=build / "rt-export-trend.png", full_page=True)
    first = page.locator(".tr-exam").first
    first.click()
    dialog = page.locator(".paper-viewer[open]")
    expect(dialog.locator("strong")).to_have_text("2024-01-01 · 0 週　OD OCT")
    expect(dialog.locator(".paper-position")).to_have_text("1 / 4")
    page.keyboard.press("ArrowLeft")
    expect(dialog.locator("strong")).to_contain_text("OS OCT")
    expect(dialog.locator(".paper-position")).to_have_text("4 / 4")
    page.keyboard.press("Escape")
    expect(page.locator("#timeline img")).to_have_count(8)
    page.locator(".paper-eyes [data-eye=OS]").click()
    expect(page.locator(".tr-ivi")).to_have_count(3)
    expect(page.locator('.tr-point[data-eye="OD"]')).to_have_count(0)
    expect(page.locator('.tr-point[data-metric="ParaSuperior"]')).to_have_count(3)
    page.locator('.tr-point[data-metric="PeriNasal"]').first.press("Enter")
    expect(dialog.locator("strong")).to_contain_text("OS OCT")
    expect(dialog.locator(".paper-position")).to_have_text("1 / 2")
    dialog.get_by_role("button", name="關閉").click()
    page.locator('.tr-point[data-metric="CST"]').first.click()
    expect(dialog.locator("strong")).to_contain_text("OS OCT")
    expect(dialog.locator(".paper-position")).to_have_text("1 / 2")
    dialog.get_by_role("button", name="關閉").click()
    page.get_by_role("button", name="logMAR").click()
    expect(page.locator('.tr-point[data-metric="VA"]').first).to_have_attribute("data-value", "0.30")
    for width in (360, 640, 1024):
        page.set_viewport_size({"width": width, "height": 800})
        assert page.evaluate("document.body.scrollWidth <= innerWidth+1"), width
    page.set_viewport_size({"width": 1200, "height": 855})
    for checkbox in page.locator(".tr-zones input").all():
        checkbox.check()
    expect(page.locator(".tr-zones input:checked")).to_have_count(8)
    _print_and_jump(page)
    expect(page.locator("#timeline img")).to_have_count(8)


def _zoom(page):
    """Exercise the self-contained controls on a two-image report, returning to its first page."""
    viewer = page.locator(".paper-viewer[open]")
    image = viewer.locator("img")
    pages = viewer.locator(".paper-position")
    percent = viewer.locator(".rt-zoom .rt-percent")
    steps = viewer.locator(".rt-zoom-step")
    expect(steps).to_have_count(2)
    expect(viewer.locator("[data-fit=best]")).to_have_attribute("aria-pressed", "true")
    percent.fill("125")
    percent.press("ArrowRight")
    expect(pages).to_have_text("1 / 2")
    percent.press("Enter")
    expect(percent).to_have_value("125%")
    steps.last.click()
    expect(percent).to_have_value("150%")
    steps.first.click()
    expect(percent).to_have_value("125%")
    for key, number in (("End", 2), ("Home", 1)):
        page.keyboard.press(key)
        expect(pages).to_have_text(f"{number} / 2")
        expect(percent).to_have_value("125%")
        assert image.evaluate("""async img=>{
            await img.decode();
            return Math.abs(img.getBoundingClientRect().width-img.naturalWidth*1.25)<1;
        }""")
    before = page.viewport_size
    page.set_viewport_size({"width": 360, "height": 640})
    assert viewer.evaluate("v=>v.scrollWidth<=v.clientWidth+1 && v.offsetWidth<=innerWidth")
    for mode in ("width", "height", "best"):
        button = viewer.locator(f"[data-fit={mode}]")
        button.click()
        expect(button).to_have_attribute("aria-pressed", "true")
        assert image.evaluate("""(img,mode)=>{
            const viewport=img.parentElement, box=img.getBoundingClientRect();
            if (mode==="width") return Math.abs(box.width-viewport.clientWidth)<2;
            if (mode==="height") return Math.abs(box.height-viewport.clientHeight)<2;
            return box.width<=viewport.clientWidth+1 && box.height<=viewport.clientHeight+1;
        }""", mode), mode
    page.set_viewport_size(before)


def _single_views(page, *, glaucoma=False):
    """A single-view download has no second tab or broken jump back to the timeline."""
    for chart in (True, False):
        page.evaluate("() => { window.done = exportCourse(); }")
        dialog = page.locator(".r-proof")
        timeline = dialog.get_by_label("影像時間軸", exact=True)
        graph = dialog.get_by_label("趨勢圖", exact=True)
        download = dialog.locator(".r-strong")
        expect(timeline).to_be_checked()
        expect(graph).to_be_checked()
        timeline.uncheck()
        graph.uncheck()
        expect(download).to_be_disabled()
        expect(dialog).to_contain_text("至少勾選一種")
        (graph if chart else timeline).check()
        if chart:
            expect(dialog).to_contain_text("附上勾選的影像")
        dialog.get_by_label("另外列出實際日期").uncheck()
        with page.expect_download() as event:
            download.click()
        page.evaluate("() => window.done")
        path = event.value.path()
        html = path.read_text(encoding="utf8")
        assert "PRIVATE_" not in html and "2024-" not in html and "http://retina.test" not in html
        with tempfile.TemporaryDirectory() as directory, page.context.browser.new_context(
                service_workers="block", offline=True) as context:
            path = Path(directory) / event.value.suggested_filename
            event.value.save_as(path)
            saved = context.new_page()
            saved.set_default_timeout(6000)
            errors = []
            saved.on("pageerror", lambda error, log=errors: log.append(str(error)))
            saved.on("request", lambda req, log=errors, file=path: log.append(req.resource_type) if req.url != file.as_uri() else None)
            saved.goto(path.as_uri())
            assert not errors, errors
            expect(saved.locator(".paper-tabs,.ctw-jump")).to_have_count(0)
            expect(saved.locator("#timeline" if chart else "#chart")).to_have_count(0)
            if chart:
                expect(saved.locator("#chart")).to_be_visible()
                if glaucoma:
                    expect(saved.locator('.gt-point[data-exam="RNFL"]')).to_have_count(1)
                    expect(saved.locator('.gt-point[data-exam="Fovea"]')).to_have_count(1)
                    expect(saved.locator(".gt-state")).to_have_count(2)
                    saved.locator('.gt-point[data-exam="RNFL"]').press("Enter")
                else:
                    expect(saved.locator('.tr-point[data-metric="ParaSuperior"]')).to_have_count(6)
                    expect(saved.locator('.tr-point[data-metric="PeriNasal"]')).to_have_count(0)
                    saved.locator(".tr-exam").first.press("Enter")
            elif glaucoma:
                saved.locator("#expand").check()
                readings = saved.locator(".paper-metrics")
                expect(readings.filter(has_text="RNFL")).to_contain_text("第 2 頁")
                expect(readings.filter(has_text="Off")).to_contain_text("待核對")
                expect(readings.filter(has_text="<0")).to_contain_text("已核對")
                readings.get_by_role("button", name="RNFL").click()
            else:
                expect(saved.locator('#timeline [data-zone="PeriNasal"]')).to_have_count(6)
                saved.locator(".photo:visible").first.click()
            expect(saved.locator(".paper-viewer")).to_be_visible()
            if glaucoma:
                expect(saved.locator(".paper-position")).to_have_text("2 / 2")
                saved.keyboard.press("ArrowLeft")
                expect(saved.locator(".paper-position")).to_have_text("1 / 2")
            saved.keyboard.press("Escape")
            saved.emulate_media(media="print")
            expect(saved.locator("#chart" if chart else "#timeline")).to_be_visible()
            assert not errors, errors


def _course(page, preview):
    """Exercise the real export workflow with deterministic illustrations, never patient files."""
    page.set_viewport_size({"width": 1200, "height": 855})
    _load_export(page, "retina-trend.js", "retina-export.js")
    count = page.evaluate("""async () => {
        let seed = 42;
        const noise = ()=> (seed=seed*16807%2147483647)/2147483647;
        async function scan(eye,day,extra) {
            const canvas=document.createElement("canvas");
            const w=canvas.width=860,h=canvas.height=340;
            const ctx=canvas.getContext("2d");
            const pixels=ctx.createImageData(w,h).data;
            // Procedural bands and grain for exercising aspect ratios and scale.
            const g=x=>Math.exp(-x*x);
            const depth=(eye==="OD"?49:30)-day*11;
            const phase=eye==="OD"?0:1.2;
            for (let x=0;x<w;x++) {
                const dx=x-w*(extra ? .45 : .52);
                const base=214+24*Math.sin(x/224+phase)+8*Math.cos(x/139+phase);
                const surface=base-95+37*g(dx/72)-depth*g((dx+48)/147);
                const shade=.74+.26*noise()-.39*g((dx+202)/10)-.41*g((dx-130)/13);
                const layers=[surface,surface+8,surface+32,base-34,base-15,base-7,base];
                for (let y=0;y<h;y++) {
                    const n=noise();
                    const delta=Math.min(...layers.map(b=>Math.abs(y-b)));
                    let v=5+9*n*n;
                    if (y>surface && y<base) v+=33+24*Math.cos((y-surface)/7)+n*51;
                    if (y>base) v+=(74+50*Math.cos(x/19+y/14))*g((y-base)/85);
                    v+=135*g(delta/2.5)+95*g((y-base)/6);
                    if (day!==2) v*=1-.93*g((dx+54)/60)*g((y-surface-42)/(depth*.74));
                    v*=shade*(.26+1.8*n*n);
                    const i=(y*w+x)*4;
                    pixels[i]=v*.98; pixels[i+1]=v; pixels[i+2]=v*1.02; pixels[i+3]=255;
                }
            }
            ctx.putImageData(new ImageData(new Uint8ClampedArray(pixels),w,h),0,0);
            ctx.font="18px sans-serif";
            ctx.fillStyle="#abb9ba";
            ctx.fillText("DEMO   /   "+eye+"   ·   模擬影像",24,32);
            return URL.createObjectURL(await new Promise(resolve=>canvas.toBlob(resolve)));
        }
        const view={mrn:"PRIVATE_MRN", dates:[],events:[]};
        const pick={images:[],acuity:[],events:[],origin:"2024-01-29",zones:["CST","ParaSuperior","PRIVATE_ZONE"]};
        for (const [day,date] of ["2024-01-01","2024-01-29","2024-03-11"].entries()) {
            const row={date,acuity:[],reports:[]};
            const report={name:"Microsonography",images:[],text:"PRIVATE_TEXT"};
            row.reports.push(report);
            view.dates.push(row);
            for(const eye of ["OD","OS"]) {
                const id="PRIVATE_"+day+eye;
                const right=eye==="OD";
                const value=(right?[361,299,275]:[326,291,281])[day];
                const va=String((right?[.3,.5,.7]:[.5,.6,.8])[day]);
                row.acuity.push({id,eye,va,vacc:String((right?[.4,.6,.8]:[.6,.7,.9])[day])});
                pick.acuity.push(id);
                const metrics=Object.keys(RetinaTrend.zones).map(name=>({
                    name,eye,value,verified:day!==1,raw_text:"PRIVATE_OCR"
                }));
                metrics.push({name:"PRIVATE_FIELD",eye,value:333},
                    {name:"PeriNasal",eye:right?"OS":"OD",value:4321},
                    {name:"ParaSuperior",eye,value:3456,unit:"mm"});
                const image={id,eye,url:await scan(eye,day,false),mime:"image/png",metrics};
                report.images.push(image);
                pick.images.push(id);
                if(day===0) {
                    report.images.push({...image,id:id+"b",url:await scan(eye,day,true),metrics:[]});
                    pick.images.push(id+"b");
                }
                view.events.push({id,date,eye,drug:right?(day?"E8":"E2"):"V"});
                pick.events.push(id);
            }
        }
        // Data the user did not pick must never appear in the chart or the document source.
        const other="2024-04-01";
        view.events.push({id:"skip",date:other,eye:"OD",drug:"L"});
        view.dates.push({date:other,acuity:[{id:"skip",eye:"OD",va:"1.75"}],reports:[]});
        view.dates[0].reports[0].images.push({id:"skip",eye:"OS",url:"https://retina.test/PRIVATE_ASSET"});
        // The clinical viewer and its selection can be newest-first. Both report tabs start at the oldest visit.
        const summaryLines=view.dates.slice(0,3).map(row=>row.date+"　影像 "+row.reports[0].images.length);
        view.dates.reverse();
        view.events.reverse();
        for (const ids of [pick.images,pick.acuity,pick.events]) ids.reverse();
        window.exportCourse = ()=>RetinaExport.prepare(view,pick,{
            summary:"影像 8　視力 6　IVI 6　含已隱藏項目 2 筆",
            summaryLines
        });
        window.done = exportCourse();
        return pick.images.length;
    }""")
    expect(page.locator(".r-proof")).to_be_visible()
    expect(page.locator(".r-proof summary")).to_contain_text("含已隱藏項目")
    page.locator(".r-proof summary").click()
    expect(page.locator(".r-proof details div")).to_have_count(3)
    expect(page.get_by_label("另外列出實際日期")).to_be_checked()
    with page.expect_download() as download:
        page.locator(".r-proof .r-strong").click()
    assert download.value.suggested_filename == "IVI-course.html"
    page.evaluate("() => window.done")
    # Navigate the download independently. Nothing from the exporting workspace is available.
    path = download.value.path()
    _single_views(page)
    page.route("http://retina.test/download", lambda route: route.fulfill(path=path, content_type="text/html"))
    page.goto("http://retina.test/download")
    expect(page.locator("h1")).to_have_text("IVI 病程")
    expect(page.locator("h2 span")).to_have_text(WEEKS)
    expect(page.locator("h2 small")).to_have_text(DATES)
    expect(page.locator("img")).to_have_count(count)
    assert b"PRIVATE_" not in path.read_bytes()
    assert b"2024-04-01" not in path.read_bytes()
    expect(page.locator("script[src],iframe,link,[href]")).to_have_count(0)
    expect(page.locator("script[nonce]")).to_have_count(1)
    _trend(page, preview)
    assert page.evaluate("""() => [...document.querySelectorAll("article")].every(day=>{
        const [od,os]=day.querySelectorAll(".images .cell");
        return od.getBoundingClientRect().right <= os.getBoundingClientRect().left+1 &&
            day.querySelector(".images").getBoundingClientRect().bottom <=
            day.querySelector(".treatments").getBoundingClientRect().top;
    })""")
    first = page.locator("article").first
    deck = first.locator('.images [data-eye="OD"] .deck')
    expect(deck.locator("figure:visible")).to_have_count(1)
    deck.locator('[title="下一張"]:visible').click()
    expect(deck.locator("figure").nth(1)).to_be_visible()
    deck.locator('[title="上一張"]:visible').click()
    expect(deck.locator("figure").first).to_be_visible()
    photo = deck.locator("img:visible")
    widths = []
    for width in (1800, 1920, 2500):
        page.set_viewport_size({"width": width, "height": 1080})
        widths.append(photo.bounding_box()["width"])
    assert widths[0] < widths[1] < widths[2] and widths[1] > 720, widths
    page.set_viewport_size({"width": 1200, "height": 855})
    photo.click()
    viewer = page.locator(".paper-viewer[open]")
    expect(viewer.locator("strong")).to_contain_text("OD OCT")
    expect(viewer.locator(".paper-position")).to_have_text("1 / 2")
    _zoom(page)
    viewer.locator("img").click()
    expect(viewer.locator(".original")).to_be_visible()
    page.keyboard.press("ArrowRight")
    expect(viewer.locator(".paper-position")).to_have_text("2 / 2")
    expect(viewer.locator(".original")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(deck.locator(".slide").last).to_be_checked()
    expect(deck.locator("figure").last.locator("img")).to_be_visible()
    page.keyboard.press("ArrowLeft")
    expect(deck.locator(".slide").first).to_be_checked()
    page.keyboard.press("Enter")
    expect(viewer.locator(".paper-position")).to_have_text("1 / 2")
    page.keyboard.press("Escape")
    expect(deck.locator("img")).to_have_count(2)
    page.locator("#expand").check()
    expect(page.locator("img:visible")).to_have_count(count)
    page.locator("#expand").uncheck()
    page.emulate_media(media="print")
    expect(page.locator("img:visible")).to_have_count(count)
    page.evaluate("async () => Promise.all([...document.images].map(img => img.decode()))")
    assert page.pdf(format="A4", print_background=True).startswith(b"%PDF-")
    page.emulate_media(media="screen")
    for width in (360, 640, 1024):
        page.set_viewport_size({"width": width, "height": 800})
        assert page.evaluate("document.body.scrollWidth <= innerWidth+1"), width
    if preview:
        page.set_viewport_size({"width": 1200, "height": 855})
        page.evaluate("window.scrollTo(0, 0)")
        build = STATIC.parents[1] / ".build"
        build.mkdir(parents=True, exist_ok=True)
        download.value.save_as(build / "IVI-course-demo.html")
        page.screenshot(path=build / "rt-report-new.png", full_page=True)


def _paper_pan(page, width, count, preview):
    """Keep visit dates fixed and exam headers aligned through pan, fold and resize."""
    pan = page.locator(".paper-pan")
    left, right = pan.locator("button").all()
    board = page.locator(".paper-scroll")
    columns = page.locator(".columns > button")
    before = page.viewport_size

    def aligned():
        return board.evaluate("""board=>{
            const headers=[...document.querySelectorAll('.columns > button')].map(n=>n.getBoundingClientRect());
            const start=board.getBoundingClientRect().left;
            const rails=[...document.querySelectorAll('.columns > .when, article > h2, article > .values')];
            return rails.every(n=>!n.offsetWidth || Math.abs(n.getBoundingClientRect().left-start)<2) &&
                headers.every(h=>h.width>=320) && [...board.querySelectorAll('[data-col]')].every(cell=>{
                    const col=Number(cell.dataset.col), box=cell.getBoundingClientRect();
                    const last=cell.dataset.eye==="OU" ? col+1 : col;
                    return Math.abs(box.left-headers[col].left)<2 && Math.abs(box.right-headers[last].right)<2;
                });
        }""")

    expect(pan).to_be_hidden()
    assert aligned()
    page.set_viewport_size({"width": width, "height": 820})
    expect(pan).to_be_visible()
    expect(pan.locator("span")).to_contain_text("往右")
    expect(left).to_be_disabled()
    assert board.evaluate("el=>el.scrollWidth>el.clientWidth && document.body.scrollWidth<=innerWidth+1")
    right.click()
    expect(right).to_be_disabled()
    expect(pan.locator("span")).to_contain_text("往左")
    assert board.evaluate("el=>el.scrollLeft>0 && el.scrollLeft+el.clientWidth>=el.scrollWidth-1")
    assert aligned()
    if preview:
        page.screenshot(path=STATIC.parents[1] / ".build" / (preview+"-pan.png"))
    left.click()
    expect(left).to_be_disabled()
    assert aligned()
    right.click()
    columns.last.click()
    expect(pan).to_be_hidden()
    assert board.evaluate("el=>el.scrollWidth<=el.clientWidth+1 && !el.scrollLeft")
    page.locator(".columns .restore").click()
    expect(pan).to_be_visible()
    assert aligned()
    page.set_viewport_size({"width": 901, "height": 820})
    board.dispatch_event("wheel", {"shiftKey": True, "deltaY": 120})
    expect(pan.locator("span")).to_contain_text("左右")
    assert board.evaluate("el=>el.scrollLeft>0")
    assert aligned()
    columns.last.focus()
    expect(right).to_be_disabled()
    assert aligned()
    page.emulate_media(media="print")
    expect(pan).to_be_hidden()
    expect(board.locator("img:visible")).to_have_count(count)
    assert board.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    page.emulate_media(media="screen")
    for narrow in (900, 380):
        page.set_viewport_size({"width": narrow, "height": 820})
        expect(pan).to_be_hidden()
        expect(page.locator(".columns")).to_be_hidden()
        assert board.evaluate("el=>el.scrollWidth<=el.clientWidth+1 && document.body.scrollWidth<=innerWidth+1")
    page.set_viewport_size(before)
    expect(pan).to_be_hidden()
    assert aligned()


def _pending_fag(page, deck):
    """Hold the second scan until another turn or a close has superseded it."""
    photos = deck.locator("img")
    viewer = page.locator(".paper-viewer[open]")
    position = viewer.locator(".paper-position")
    for close in (False, True):
        pending = photos.nth(1).evaluate_handle("""img=>{
            const hold={}, decode=img.decode.bind(img);
            img.decode=async ()=>{
                delete img.decode;
                await decode();
                await new Promise(resolve=>hold.resume=resolve);
            };
            return hold;
        }""")
        photos.first.click()
        expect(position).to_have_text("1 / 3")
        toolbar = viewer.locator(".rt-zoom").element_handle()
        page.keyboard.press("ArrowRight")
        page.wait_for_function("hold=>!!hold.resume", arg=pending)
        expect(position).to_have_text("1 / 3")
        expect(viewer.locator("img")).to_have_js_property("naturalWidth", 405)
        assert toolbar.evaluate("el=>el.isConnected && el.offsetWidth>0")
        if close:
            page.keyboard.press("Escape")
            expect(viewer).to_have_count(0)
        else:
            page.keyboard.press("ArrowRight")
            expect(position).to_have_text("3 / 3")
        pending.evaluate("""hold=>{
            hold.resume();
            return new Promise(resolve=>requestAnimationFrame(()=>resolve()));
        }""")
        pending.dispose()
        if not close:
            expect(position).to_have_text("3 / 3")
            expect(viewer.locator("img")).to_have_js_property("naturalWidth", 407)
            assert toolbar.evaluate("el=>el.isConnected")
            page.keyboard.press("Home")
            expect(position).to_have_text("1 / 3")
            page.keyboard.press("Escape")
        expect(photos).to_have_count(3)
        expect(photos.first).to_be_visible()
        expect(photos.nth(1)).to_be_hidden()

    # Printing while enlarged must also include the scan borrowed by the dialog.
    photos.first.click()
    expect(position).to_have_text("1 / 3")
    page.evaluate("window.dispatchEvent(new Event('beforeprint'))")
    expect(viewer).to_have_count(0)
    expect(photos).to_have_count(3)
    page.evaluate("window.dispatchEvent(new Event('afterprint'))")

    # A failed decode must not replace the readable scan or advance the next request.
    photos.nth(1).evaluate("""img=>{ img.decode=async ()=>{
        delete img.decode;
        throw new Error("Synthetic decode failure");
    }; }""")
    deck.locator('[title="下一張"]:visible').click()
    expect(deck.get_by_role("alert")).to_contain_text("第 2 張")
    expect(photos.first).to_be_visible()


def _touch_report(page, photos):
    """Send touch input through Edge so native scrolling and synthesized clicks also apply."""
    before = page.viewport_size
    count = photos.count()
    viewer = page.locator(".paper-viewer[open]")
    stage = viewer.locator(":scope > div")
    position = viewer.locator(".paper-position")
    touch = page.context.new_cdp_session(page)
    timestamp = time.time()

    def gesture(target, *paths):
        nonlocal timestamp
        target.scroll_into_view_if_needed()
        box = target.bounding_box()
        x, y = box["x"] + box["width"]/2, box["y"] + box["height"]/2
        # All offsets are horizontal and relative to the target centre. No path means tap.
        fingers = paths or ((0, 0),)
        # Space out gesture timestamps so Edge does not treat a tap as a fling stop.
        timestamp += .5
        for step in range(5 if paths else 1):
            timestamp += .05
            touch.send("Input.dispatchTouchEvent", {
                "type": "touchMove" if step else "touchStart",
                "timestamp": timestamp,
                "touchPoints": [{"id": i, "x": x + a + (b-a)*step/4, "y": y}
                                for i, (a, b) in enumerate(fingers)],
            })
        timestamp += .05
        touch.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": [], "timestamp": timestamp})

    try:
        page.set_viewport_size({"width": 390, "height": 844})
        touch.send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 2})
        left, right = (65, -65), (-65, 65)
        gesture(photos.first, left)
        expect(photos.nth(1)).to_be_visible()
        expect(page.get_by_role("alert")).to_have_count(0)
        expect(viewer).to_have_count(0)
        gesture(photos.nth(1), right)
        expect(photos.first).to_be_visible()
        gesture(photos.first)
        expect(position).to_have_text(f"1 / {count}")
        gesture(stage, left)
        expect(position).to_have_text(f"2 / {count}")
        gesture(stage, right)
        expect(position).to_have_text(f"1 / {count}")
        expect(viewer.locator("[data-fit=best]")).to_have_attribute("aria-pressed", "true")
        percent = viewer.locator(".rt-percent")
        scale = percent.input_value()
        gesture(stage, (-40, -100), (40, 100))
        expect(percent).not_to_have_value(scale)
        enlarged = stage.evaluate("el=>el.scrollWidth/el.clientWidth")
        assert enlarged > 1.5
        assert stage.evaluate("el=>Math.abs(el.scrollLeft*2+el.clientWidth-el.scrollWidth)<6")
        start = stage.evaluate("el=>el.scrollLeft")
        gesture(stage, left)
        assert stage.evaluate("el=>el.scrollLeft") > start + 40
        gesture(stage, (-100, -60), (100, 60))
        assert 1 < stage.evaluate("el=>el.scrollWidth/el.clientWidth") < enlarged
        expect(position).to_have_text(f"1 / {count}")
        gesture(viewer.locator("[data-fit=best]"))
        expect(percent).to_have_value(scale)
        gesture(stage, left)
        expect(position).to_have_text(f"2 / {count}")
        gesture(viewer.get_by_role("button", name="關閉"))
        expect(photos.nth(1)).to_be_visible()
        gesture(photos.nth(1), right)
        expect(photos.first).to_be_visible()
        expand = page.locator("#expand")
        expand.check()
        gesture(photos.first, left)
        expand.uncheck()
        expect(photos.first).to_be_visible()
        expect(viewer).to_have_count(0)
    finally:
        touch.send("Emulation.setTouchEmulationEnabled", {"enabled": False})
        touch.detach()
        page.set_viewport_size(before)


def _ivi_columns(page, preview):
    """Keep shared images, exam columns, and multiple reports of one kind distinct."""
    page.set_viewport_size({"width": 1920, "height": 920})
    _load_export(page, "retina-trend.js", "retina-export.js")
    page.evaluate("""async () => {
        const reports=[], date="2024-01-01", images=[];
        for(const [name,sides] of [
            ["Microsonography",["OD","OS","OU"]],["Microsonography",["OD"]],
            ["Fundus Color Photo Picture, eac",[""]],["FAG",["OD","OD","OD","OS"]]
        ]) {
            const report={name,images:[]};
            reports.push(report);
            for (const eye of sides) {
                const canvas=document.createElement("canvas"), ctx=canvas.getContext("2d");
                const id="PRIVATE_"+images.length;
                canvas.width=400+images.length;
                ctx.fillStyle="#18403c";
                ctx.fillRect(0,0,canvas.width,canvas.height);
                ctx.fillStyle="white";
                ctx.font="22px sans-serif";
                ctx.fillText("DEMO "+(images.length+1)+"  "+eye,20,72);
                const url=URL.createObjectURL(await new Promise(resolve=>canvas.toBlob(resolve)));
                const metrics=eye==="OU" ? [
                    {name:"PeriInferior",eye:"OS",value:211},
                    {name:"PeriInferior",value:323}
                ] : name==="FAG" ? [{name:"PeriInferior",eye,value:212}] : [];
                report.images.push({id,eye,mime:"image/png",url,metrics});
                images.push(id);
            }
        }
        const data={dates:[{date,acuity:[],reports}],events:[
            {id:"PRIVATE_EVENT",date:"2024-06-01",eye:"OS",drug:"E8"}
        ]};
        window.done=RetinaExport.prepare(data,{images,events:["PRIVATE_EVENT"],acuity:[]});
    }""")
    with page.expect_download() as result:
        page.locator(".r-proof .r-strong").click()
    page.evaluate("() => window.done")
    path = result.value.path()
    _embedded(result.value, webp=9)
    page.route("http://retina.test/columns", lambda route: route.fulfill(path=path, content_type="text/html"))
    page.goto("http://retina.test/columns")
    only = page.get_by_label("只看有報告的日期")
    only.check()
    expect(page.locator("article:visible")).to_have_count(1)
    page.get_by_role("tab", name="趨勢圖").click()
    expect(only).to_be_hidden()
    expect(page.locator("#timeline [data-zone]")).to_have_count(1)
    expect(page.locator(".tr-zones input:checked")).to_have_count(0)
    page.get_by_role("checkbox", name="外圈下方").check()
    reading = page.locator('.tr-point[data-metric="PeriInferior"]')
    expect(reading).to_have_count(1)
    expect(reading).to_have_attribute("data-eye", "OS")
    expect(reading).to_have_attribute("data-value", "211")
    page.locator(".tr-ivi").click()
    page.get_by_role("button", name="查看當日時間軸").click()
    expect(only).not_to_be_checked()
    expect(page.locator("article").last).to_be_focused()
    only.check()
    columns = page.locator(".columns > button")
    expect(columns).to_have_text(["OCT OD", "OCT OS", "Color", "FAG OD", "FAG OS"])
    shared = page.locator('.images .cell[data-eye="OU"] img')
    color = page.locator('.images .cell[data-eye="Color"] img')
    fag = page.locator('.images .deck[data-exam="FAG"] img')
    expect(shared).to_have_count(1)
    expect(shared).to_be_visible()
    expect(color).to_be_hidden()
    expect(fag).to_have_count(4)
    expect(fag.first).to_be_hidden()
    expect(fag.last).to_be_hidden()
    columns.nth(2).click()
    expect(color).to_be_visible()
    expect(color).to_have_attribute("alt", "Color")
    page.locator("#timeline .restore").click()
    for img, eye in ((fag.first, "OD"), (fag.last, "OS")):
        expect(img).to_be_visible()
        expect(img).to_have_attribute("alt", eye+" FAG")
    _paper_pan(page, 1650, 9, "rt-export" if preview else None)
    if preview:
        page.screenshot(path=STATIC.parents[1] / ".build" / "rt-export-columns.png", full_page=True)
    scans = page.locator('.images [data-eye="OD"] .deck[data-exam="FAG"]')
    _pending_fag(page, scans)
    _touch_report(page, scans.locator("img"))
    columns.first.click()
    expect(shared).to_be_visible()
    columns.nth(1).click()
    expect(shared).to_be_hidden()
    page.locator("#timeline .restore").click()
    od = page.locator('.images [data-eye="OD"] .deck[data-exam="OCT"] img')
    expect(od).to_have_count(2)
    od.first.click()
    viewer = page.locator(".paper-viewer[open]")
    expect(viewer.locator(".paper-position")).to_have_text("1 / 2")
    expect(viewer.locator("img")).to_have_js_property("naturalWidth", 400)
    page.keyboard.press("ArrowRight")
    expect(viewer.locator("strong")).to_contain_text("OU OCT")
    expect(viewer.locator("img")).to_have_js_property("naturalWidth", 402)
    page.keyboard.press("Escape")
    expect(shared).to_be_visible()
    od.last.click()
    expect(viewer.locator(".paper-position")).to_have_text("1 / 1")
    expect(viewer.locator("img")).to_have_js_property("naturalWidth", 403)
    page.keyboard.press("Escape")
    page.locator("h2 button").first.click()
    expect(shared).to_be_hidden()
    page.emulate_media(media="print")
    expect(page.locator("article img:visible")).to_have_count(9)
    expect(page.locator("article:visible")).to_have_count(2)
    page.emulate_media(media="screen")
    page.locator(".restore-days").click()
    expect(page.locator("article img:visible")).to_have_count(7)


def _glaucoma_filters(page):
    """Folding and report-only filtering must not drop data from the chart or print."""
    days = page.locator("#timeline article")
    compact = page.locator("article.compact")
    readings = compact.locator(".values > .readings")
    expect(readings).to_be_visible()
    rx = compact.locator(".treatments .rx")
    expect(rx).to_contain_text("Xalatan")
    date = compact.locator("h2 button")
    date.click()
    expect(date).to_have_attribute("aria-expanded", "false")
    expect(readings).to_be_hidden()
    expect(rx).to_be_hidden()
    only = page.locator("#reports-only")
    only.check()
    expect(compact).to_be_hidden()
    page.get_by_role("tab", name="趨勢圖").click()
    expect(only).to_be_hidden()
    _dual_dates(page)
    page.get_by_label("趨勢圖日期").select_option(DATES[1])
    page.get_by_role("button", name="查看當日時間軸").click()
    expect(compact).to_be_focused()
    expect(date).to_have_attribute("aria-expanded", "true")
    expect(only).not_to_be_checked()
    expect(readings).to_be_visible()
    expect(rx).to_be_visible()

    oct_head = page.locator(".columns > button").first
    oct_cell = days.first.locator('.exam[data-kind="oct"]')
    oct_head.click()
    expect(oct_head).to_have_attribute("aria-expanded", "false")
    expect(oct_cell.locator("img:visible")).to_have_count(0)
    oct_cell.locator(".reveal").click()
    expect(oct_head).to_have_attribute("aria-expanded", "true")
    expect(oct_cell.locator("img:visible")).to_have_count(2)
    for column in page.locator(".columns > button").all():
        column.click()
    expect(days.locator("figure:visible")).to_have_count(0)
    assert days.evaluate_all("""rows=>rows.every(row=>{
        const strip=row.querySelector(".treatments").getBoundingClientRect();
        return Math.abs(strip.right-row.getBoundingClientRect().right)<2 &&
            Math.abs(strip.left-row.querySelector(".values").getBoundingClientRect().right)<2;
    })""")
    days.first.locator("h2 button").click()
    expect(days.first.locator(".treatments")).to_be_hidden()
    days.last.locator("h2 button").click()
    expect(days.last.locator(".readings")).to_be_hidden()
    expect(days.last.locator(".exam:visible")).to_have_count(0)
    expect(page.locator("article.day-folded > .treatments")).to_have_count(2)
    expect(page.locator("article.day-folded > .treatments:visible")).to_have_count(0)
    only.check()
    page.emulate_media(media="print")
    expect(page.locator("article:visible")).to_have_count(3)
    expect(days.locator(".readings:visible")).to_have_count(3)
    expect(days.locator(".treatments .rx:visible")).to_have_count(7)
    expect(days.locator(".treatments .procedure:visible")).to_have_count(3)
    expect(days.locator("figure img:visible")).to_have_count(9)
    expect(days.locator("figure [data-step]:visible")).to_have_count(0)
    page.emulate_media(media="screen")
    expect(compact).to_be_hidden()
    only.uncheck()
    page.locator("#timeline .restore").click()
    expect(oct_head).to_have_attribute("aria-expanded", "true")
    page.locator(".restore-days").click()
    expect(days.last.locator(".readings")).to_be_visible()
    expect(days.locator(".treatments:visible")).to_have_count(3)
    page.locator("#expand").check()
    expect(days.locator("figure img:visible")).to_have_count(9)
    page.locator("#expand").uncheck()
    expect(days.locator("figure img:visible")).to_have_count(6)


def _glaucoma_timeline(page, preview):
    """One column per exam and independent paging for reports from the same visit."""
    page.set_viewport_size({"width": 1920, "height": 900})
    days = page.locator("#timeline article")
    expect(days).to_have_count(3)
    expect(page.locator(".columns > button[aria-expanded]")).to_have_text(["OCT", "VF", "Color", "Pachometry"])
    expect(days.locator(".values h2 span")).to_have_text(WEEKS)
    expect(days.locator(".values h2 small")).to_have_text(DATES)
    for text in ("VA", "0.3", "IOP", "11"):
        expect(days.first.locator(".values")).to_contain_text(text)
    expect(days.locator(".values > :not(h2,.readings)")).to_have_count(0)
    expect(page.locator("article > .treatments .rx")).to_have_count(7)
    expect(page.locator("article > .treatments .procedure")).to_have_count(3)
    assert days.evaluate_all("""rows => {
        const bounds = [...document.querySelectorAll('.columns > *')].map(node=>node.getBoundingClientRect());
        const first = rows[0].querySelector(".values > .readings").getBoundingClientRect();
        return bounds.every((box,i)=>!i || bounds[i-1].right<=box.left+1) && rows.every(row=>{
            const readings=row.querySelector(".values > .readings").getBoundingClientRect();
            if (Math.abs(readings.left-first.left)>1 || Math.abs(readings.right-first.right)>1) return false;
            const left=row.querySelector(".values"), events=row.querySelector(".treatments").getBoundingClientRect();
            if (Math.abs(events.left-bounds[1].left)>2 || Math.abs(events.right-bounds.at(-1).right)>2) return false;
            if (row.classList.contains("compact"))
                return !row.querySelector(".exam") && events.top<left.getBoundingClientRect().bottom;
            const cells = [left, ...row.querySelectorAll(".exam")];
            return cells.slice(1).map(node=>node.dataset.kind).join() === "oct,vf,color,pachometry" &&
                cells.slice(1).every(cell=>cell.getBoundingClientRect().bottom<=events.top+1) &&
                cells.every((cell,i)=>Math.abs(bounds[i].left-cell.getBoundingClientRect().left)<2);
        });
    }""")
    expect(days.locator("figure")).to_have_count(6)
    expect(days.locator("figure img")).to_have_count(9)
    expect(days.locator("figure img:visible")).to_have_count(6)
    _paper_pan(page, 1380, 9, "glaucoma-export" if preview else None)
    vf = days.first.locator('.exam[data-kind="vf"] img')
    expect(vf).to_have_js_property("naturalWidth", 160)
    for width in (2400, 360):
        page.set_viewport_size({"width": width, "height": 420})
        assert vf.evaluate("""img=>{
            const box=img.getBoundingClientRect(), frame=img.closest("figure").getBoundingClientRect();
            return Math.abs(box.width-frame.width)<1 && Math.abs(box.height-box.width*1.5)<1 &&
                box.height>innerHeight && Math.abs(img.parentElement.getBoundingClientRect().height-box.height)<1;
        }"""), width
    page.set_viewport_size({"width": 1920, "height": 900})
    if preview:
        page.screenshot(path=STATIC.parents[1] / ".build" / "glaucoma-export.png", full_page=True)
    octs = days.first.locator('.exam[data-kind="oct"] figure')
    expect(octs).to_have_count(2)
    photos = octs.first.locator("img")
    pdf = octs.last.locator("img")
    expect(pdf).to_have_count(2)
    _touch_report(page, photos)
    forward = octs.first.locator('button[data-step="1"]')
    forward.click()
    expect(photos.last).to_be_visible()
    expect(pdf.first).to_be_visible()
    photos.last.click()
    expect(page.locator(".paper-position")).to_have_text("2 / 2")
    expect(page.locator("dialog img")).to_have_js_property("naturalWidth", 160)
    page.keyboard.press("ArrowLeft")
    expect(page.locator(".paper-position")).to_have_text("1 / 2")
    expect(page.locator("dialog img")).to_have_js_property("naturalWidth", 300)
    _zoom(page)
    page.keyboard.press("Escape")
    expect(photos).to_have_count(2)
    expect(photos.first).to_be_visible()
    forward.press("ArrowRight")
    expect(photos.last).to_be_visible()
    octs.first.locator('button[data-step="-1"]').click()
    expect(photos.first).to_be_visible()
    octs.last.locator('button[data-step="1"]').click()
    expect(pdf.last).to_be_visible()
    expect(photos.first).to_be_visible()
    _glaucoma_filters(page)
    expect(pdf.last).to_be_visible()
    expect(pdf.first).to_be_hidden()
    for width in (360, 640, 1024):
        page.set_viewport_size({"width": width, "height": 800})
        assert page.evaluate("document.body.scrollWidth <= innerWidth+1"), width
        expect(days.locator(".readings:visible")).to_have_count(3)
        expect(days.locator(".treatments:visible")).to_have_count(3)
        if width <= 640:
            assert days.evaluate_all("""rows=>rows.every(row=>{
                const area=row.querySelector(".treatments").getBoundingClientRect();
                return [...row.querySelectorAll(".values,.exam")].every(n=>n.getBoundingClientRect().bottom<=area.top+1);
            })"""), width
        expect(days.locator("figure img:visible")).to_have_count(6)
    page.set_viewport_size({"width": 1200, "height": 855})


def _glaucoma(page, preview, jpeg):
    _load_export(page, "glaucoma-trend.js", "glaucoma-export.js")
    selected = page.evaluate("""async () => {
        const canvas = document.createElement("canvas");
        const url = URL.createObjectURL(await new Promise(resolve=>canvas.toBlob(resolve)));
        canvas.width = 160;
        canvas.height = 240;
        const second = URL.createObjectURL(await new Promise(resolve=>canvas.toBlob(resolve)));
        const dates = [], medications = [];
        for (const [i,date] of ["2024-01-01","2024-02-05","2024-03-11"].entries()) {
            const measurements = [{side:"OD",exam:"IOP",value:11+i}, {side:"OS",exam:"Va",raw:"0."+ (3+i)}];
            const reports = ["oct","vf"].map(kind=>({id:kind+i,kind,images:[
                {mime:"image/png",digest:"PRIVATE_DIGEST"},{mime:"image/png",digest:"second"}
            ]}));
            dates.push({date,measurements,reports});
            medications.push({date,start:date,end:date,drug:i===1?"PRIVATE_DRUG":"Timoptol",eye:"OU",
                frequency:"BID",mechanisms:["beta"],visit_id:"PRIVATE_VISIT"+i,row_index:0});
        }
        const date = dates[0].date;
        dates[0].reports.push({id:"PRIVATE_PACHY",kind:"pachometry",images:[{mime:"image/png",digest:"PRIVATE_PAGE"}]});
        const capture = metrics=>({metrics,original:[{name:"PRIVATE_ORIGINAL"}],version:"PRIVATE_VERSION"});
        const fovea = (value,eye="OD",verified=false)=>({name:"Fovea",value,eye,verified,unit:"dB",page:1});
        dates[0].reports[1].images[0].capture=capture([fovea(98)]);
        dates[0].reports[1].images[1].capture=capture([fovea("Off"),fovea("<0","OS",true)]);
        dates[0].reports[0].images[0].capture=capture([{name:"Fovea",value:97,eye:"OD",unit:"dB",page:1}]);
        dates[0].reports.push({id:"vf-fovea",kind:"vf",images:[{mime:"image/png",digest:"extra-vf",
            capture:capture([fovea(32)])}]});
        dates[0].reports.push({id:"PRIVATE_PDF",kind:"oct",images:[{mime:"application/pdf",digest:"PRIVATE_PDF",
            capture:capture([{name:"RNFL",value:84,unit:"µm",eye:"OD",verified:true,page:2,raw:"PRIVATE_RAW"}])}]},
            {id:"PRIVATE_COLOR",kind:"color",images:[{mime:"image/jpeg",digest:"PRIVATE_COLOR"}]});
        dates[0].events = [
            {id:"PRIVATE_IR",source:"order",date,kind:"iridotomy",eye:"OS",label:"PRIVATE_ORDER"},
            {id:"PRIVATE_OP",source:"surgery",date,kind:"trabeculectomy",eye:"OD",detail:"PRIVATE_DETAIL"},
            {id:"PRIVATE_EXTRA",source:"manual",manual:true,date,kind:"other",label:"Custom <op>",eye:"OU",detail:"PRIVATE_NOTE"},
            {id:"PRIVATE_SKIP",source:"manual",manual:true,date,kind:"other",label:"PRIVATE_IGNORE",eye:"OU"}
        ];
        for (const [i,drug] of ["Timoptol","Custom <rx>","PRIVATE_OMIT"].entries()) {
            medications.push({date,start:date,end:date,drug,eye:"OD",frequency:"PRIVATE_DETAIL",mechanisms:["beta"],
                source:"manual",manual:true,detail:"PRIVATE_NOTE",id:"PRIVATE_RX"+i,row_index:"PRIVATE_RX"+i,visit_id:""});
        }
        for (const [i,drug] of ["Isobide","Mannitol"].entries()) {
            medications.push({date,start:date,end:date,drug,eye:"",oral:drug==="Isobide",mechanisms:["hyperosmotic"],
                name:"PRIVATE_FORM",row_index:1+i,visit_id:"PRIVATE_VISIT0"});
        }
        const early = "2023-11-01";
        dates.splice(1,0,{date:"2024-01-29",measurements:[
            {side:"OD",exam:"IOP",value:13},{side:"OS",exam:"Va",raw:"0.4"}
        ],reports:[]});
        const compact=dates[1].date;
        medications.push({date:compact,start:compact,end:compact,drug:"Xalatan",eye:"OD",frequency:"QD",
            mechanisms:["prostaglandin"],visit_id:"PRIVATE_COMPACT",row_index:0});
        dates.unshift({date:early,measurements:[{side:"OS",exam:"IOP",value:17}],reports:[]});
        const course = {dates,medications,manual_drugs:[{drug:"Timoptol"}]};
        const view = {folded:new Set([early,"2024-02-05"]),collapsed:new Set(["vf"]),hidden:new Set()};
        const picks = GlaucomaExport.selection(course,course,view);
        window.includeFovea = (on=true)=>picks.edit(["file","vf-fovea","extra-vf"],on);
        picks.edit(["file","vf0","second"], true);
        picks.edit(["event","PRIVATE_SKIP"], false);
        picks.edit(["event","PRIVATE_RX2"], false);
        picks.edit(["meds",date], false);
        if (picks.summary().count !== 21) throw new Error("SOAP and manual selections overlapped");
        picks.edit(["meds",date], true);
        const asset = (_,file)=>file.mime==="application/pdf" ? location.origin+"/asset?access=PRIVATE_TOKEN" :
            file.digest==="PRIVATE_COLOR" ? location.origin+"/photo?access=PRIVATE_TOKEN" :
            file.digest==="second" ? second : url;
        window.exportCourse = ()=>picks.prepare(asset,()=>true);
        window.measurementsOnly = ()=>{
            picks.clear();
            picks.edit(["reading","2024-01-29","OD","IOP"],true);
            picks.edit(["reading","2024-03-11","OS","Va"],true);
            return exportCourse();
        };
        window.noImages = ()=>{
            picks.clear();
            picks.edit(["event","PRIVATE_IR"],true);
            picks.edit(["day",compact],true);
            return exportCourse();
        };
        window.done = exportCourse();
        return picks.summary();
    }""")
    assert selected == {"count": 24, "hidden": 1}
    dates = page.get_by_label("另外列出實際日期")
    expect(dates).to_be_checked()
    names = page.get_by_label("列出自填藥名與手術名稱")
    expect(names).not_to_be_checked()
    expect(page.locator(".r-proof")).not_to_contain_text("PRIVATE_")
    expect(page.locator(".r-proof")).to_contain_text("核對自填名稱（2 項）")
    with page.expect_download() as event:
        page.locator(".r-proof .r-strong").click()
    page.evaluate("() => window.done")
    download = event.value
    assert download.suggested_filename == "Glaucoma-course.html"
    _embedded(download, jpeg=jpeg, webp=8)
    path = download.path()
    html = path.read_text(encoding="utf8")
    assert "PRIVATE_" not in html and "http://retina.test" not in html
    assert all(day in html for day in DATES) and "2023-11-01" not in html and "2024-02-05" not in html
    assert "Custom " not in html and "自訂藥物 1" in html and "其他手術 1" in html
    assert "Fovea 98" not in html and "Fovea 97" not in html
    page.evaluate('() => { window.includeFovea(); }')
    _single_views(page, glaucoma=True)
    page.evaluate('() => { window.includeFovea(false); }')
    page.evaluate("() => { window.done = exportCourse(); }")
    dates.uncheck()
    names.check()
    with page.expect_download() as named:
        page.locator(".r-proof .r-strong").click()
    page.evaluate("() => window.done")
    relative_path = named.value.path()
    html = relative_path.read_text(encoding="utf8")
    assert "PRIVATE_" not in html and "2024-" not in html
    assert "Custom &lt;op&gt;" in html and "Custom &lt;rx&gt;" in html
    page.evaluate("() => { window.done = measurementsOnly(); }")
    expect(dates).to_be_checked()
    with page.expect_download() as readings:
        page.locator(".r-proof .r-strong").click()
    page.evaluate("() => window.done")
    readings_path = readings.value.path()
    page.evaluate("() => { window.done = noImages(); }")
    with page.expect_download() as no_images:
        page.locator(".r-proof .r-strong").click()
    page.evaluate("() => window.done")
    no_images_path = no_images.value.path()
    page.route("http://retina.test/no-images", lambda route: route.fulfill(
        path=no_images_path, content_type="text/html"))
    page.goto("http://retina.test/no-images")
    expect(page.locator("article.compact")).to_have_count(2)
    expect(page.locator(".exam, #reports-only, #expand")).to_have_count(0)
    expect(page.locator(".treatments .procedure")).to_contain_text("Iridotomy")
    expect(page.locator(".treatments .rx")).to_contain_text("Xalatan")
    assert page.locator("article").evaluate_all("""rows=>rows.every(row=>{
        const events=row.querySelector(".treatments").getBoundingClientRect();
        const values=row.querySelector(".values").getBoundingClientRect();
        return events.left>=values.right-1 && events.top<values.bottom;
    })""")
    page.route("http://retina.test/readings", lambda route: route.fulfill(
        path=readings_path, content_type="text/html"))
    page.goto("http://retina.test/readings")
    expect(page.locator("article.compact .readings:visible")).to_have_count(2)
    expect(page.locator("h2 button small")).to_have_text(DATES[1:])
    expect(page.locator("h2 button span")).to_have_text(["0 週", "6 週"])
    expect(page.locator(".exam, .treatments, .rx, .procedure, #reports-only, #expand")).to_have_count(0)
    page.get_by_role("tab", name="趨勢圖").click()
    expect(page.locator(".gt-point")).to_have_count(2)
    expect(page.locator(".gt-nav option")).to_have_text(["2024-01-29 · 0 週", "2024-03-11 · 6 週"])
    page.route("http://retina.test/relative", lambda route: route.fulfill(
        path=relative_path, content_type="text/html"))
    page.goto("http://retina.test/relative")
    expect(page.locator("h2 button small")).to_have_count(0)
    expect(page.locator("h2 button span")).to_have_text(WEEKS)
    expect(page.locator("article.compact > .treatments .rx")).to_contain_text("Xalatan")
    page.get_by_role("tab", name="趨勢圖").click()
    expect(page.locator(".gt-nav option")).to_have_text(WEEKS)
    expect(page.locator(".ctw-range")).to_contain_text("10 週")
    assert "2000-" not in page.locator("body").inner_text()
    url = "http://retina.test/glaucoma"
    fallback = page.context.browser.new_page(java_script_enabled=False, offline=True, service_workers="block")
    try:
        fallback.route(url, lambda route: route.fulfill(path=path, content_type="text/html"))
        fallback.goto(url)
        expect(fallback.locator("figure img:visible")).to_have_count(9)
        expect(fallback.locator("figure [data-step]:visible")).to_have_count(0)
    finally:
        fallback.close()
    page.route(url, lambda route: route.fulfill(path=path, content_type="text/html"))
    page.goto(url)
    _glaucoma_timeline(page, preview)
    expect(page.locator(".procedure")).to_have_text([
        "醫囑 · Iridotomy · OS", "手術紀錄 · Trabeculectomy · OD", "手動 · 其他手術 1 · OU"
    ])
    expect(page.locator("article > .treatments").first).to_contain_text("手動 · Timoptol · OD")
    expect(page.locator('.rx [data-mechanism="hyperosmotic"]')).to_have_text(["高滲透壓藥物"] * 2)
    expect(page.locator(".rx b", has_text="Mannitol")).to_have_text("Mannitol")
    expect(page.locator(".rx b", has_text="Isobide")).to_have_text("Isobide · 口服")
    expect(page.locator("script[src],iframe,link,[href]")).to_have_count(0)
    expect(page.locator("script[nonce]")).to_have_count(1)
    page.get_by_role("tab", name="影像時間軸").press("End")
    _dual_dates(page)
    picker = page.get_by_label("趨勢圖日期")
    expect(picker).to_have_value(DATES[1])
    picker.select_option(DATES[0])
    expect(page.locator(".gt-point")).to_have_count(7)
    expect(page.locator(".gt-state")).to_have_count(2)
    expect(page.locator(".gt-rx")).to_have_count(7)
    category = page.locator('.gt-class-filter[data-mechanism="hyperosmotic"]')
    category.click()
    expect(page.locator(".gt-rx")).to_have_count(2)
    expect(page.locator(".gt-prescription strong")).to_have_text(["Isobide · 口服", "Mannitol"])
    category.click()
    expect(page.locator(".gt-report")).to_have_count(6)
    expect(page.locator(".gt-event")).to_have_count(3)
    page.locator('.gt-event[data-kind="other"]').click()
    expect(page.locator(".gt-detail")).to_contain_text("手動 · 其他手術 1 · OU")
    expect(page.locator(".gt-detail")).not_to_contain_text("SOAP")
    page.locator('.gt-report[data-kind="pachometry"]').click()
    expect(page.locator("dialog strong")).to_contain_text("Pachometry")
    page.keyboard.press("Escape")
    expect(page.locator(".ctw-range")).to_contain_text(DATES[-1])
    page.locator('.gt-report[data-kind="oct"]').nth(1).click()
    expect(page.locator(".paper-position")).to_have_text("2 / 2")
    expect(page.locator("dialog img")).to_have_js_property("naturalWidth", 50)
    page.keyboard.press("Escape")
    page.locator(".gt-report").first.click()
    expect(page.locator("dialog")).to_be_visible()
    page.keyboard.press("ArrowRight")
    expect(page.locator(".paper-position")).to_have_text("2 / 2")
    page.keyboard.press("Escape")
    _print_and_jump(page)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="store_true", help="save the synthetic report and screenshot")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            context = browser.new_context(offline=True, service_workers="block")
            failures = []
            pdf_requests = []

            def route(request):
                url = request.request.url
                if "&page=" in url:
                    pdf_requests.append(url.rsplit("=", 1)[-1])
                if url == "http://retina.test/":
                    request.fulfill(content_type="text/html", body="<!doctype html><title>Demo</title>")
                elif url == JPEG_URL:
                    request.fulfill(content_type="image/jpeg", body=tagged)
                elif url == JPEG_URL+"&rgb=1":
                    request.fulfill(content_type="image/jpeg", body=unusual)
                elif url == JPEG_URL+"&rotate=6":
                    request.fulfill(content_type="image/jpeg", body=rotated)
                elif url.removeprefix("http://retina.test/") in {
                    "palette.css", "clinical-time-window.css", "clinical-time-window.js", "clinical-paper.css",
                    "retina-paper.css", "retina-trend.css", "retina-trend.js",
                    "glaucoma-paper.css", "glaucoma-trend.css", "glaucoma-trend.js",
                }:
                    mime = "text/css" if url.endswith(".css") else "text/javascript"
                    request.fulfill(content_type=mime, path=STATIC / url.rsplit("/", 1)[-1])
                elif url == "http://retina.test/asset?access=PRIVATE_TOKEN&page=0":
                    request.fulfill(json={"pages": 2})
                elif url == "http://retina.test/asset?access=PRIVATE_TOKEN&page=all":
                    frame = len(png).to_bytes(4, "big") + png
                    request.fulfill(content_type="application/vnd.vghks.pdf-pages",
                                    body=(2).to_bytes(4, "big") + frame + frame)
                elif url in {f"http://retina.test/asset?access=PRIVATE_TOKEN&page={i}" for i in (1, 2)}:
                    request.fulfill(content_type="image/svg+xml",
                                    body='<svg xmlns="http://www.w3.org/2000/svg" width="50" height="50"/>')
                else:
                    failures.append(request.request.resource_type)
                    request.abort()

            context.route("**/*", route)
            page = context.new_page()
            jpeg, tagged, rotated, unusual = _jpeg_fixture(page)
            png = base64.b64decode(page.evaluate("""() => {
              const canvas=document.createElement('canvas');
              canvas.width=canvas.height=50;
              return canvas.toDataURL().split(',')[1];
            }"""))
            page.set_default_timeout(10000)
            page.on("pageerror", lambda exc: failures.append(str(exc)))
            _mount(page)
            _codecs(page, jpeg)
            _verify(page, pdf_requests)
            _course(page, args.preview)
            _ivi_columns(page, args.preview)
            _glaucoma(page, args.preview, jpeg)
            assert not failures, failures
        finally:
            browser.close()
    print("PASS: IVI and glaucoma reports, column panning, pending FAG turns, touch, VF, zoom, offline charts, "
          "sanitized JPEG, lossless WebP, PNG fallback, masks, PDF and print")


if __name__ == "__main__":
    main()
