# HTML to PDF Studio

本地网页端 HTML 转 PDF 工具。它使用本机 Google Chrome headless 渲染 HTML，适合把报告页导出为：

- 单页长 PDF：自动测量网页宽高，宽度匹配桌面网页。
- 常规分页 PDF：输出 A4 / Letter / Legal 等标准分页 PDF。

## 启动

```bash
cd /Users/wenfarong/Documents/tmp/html-pdf-web-tool
python3 server.py serve
```

然后打开：

```text
http://127.0.0.1:8787
```

## 使用

1. 拖入或选择 `.html` 文件。
2. 选择 `单页长 PDF` 或 `常规分页 PDF`。
3. 点击 `导出 PDF`。
4. 转换完成后点击 `下载 PDF`。

也可以在页面里填写本机 HTML 路径，例如：

```text
/Users/wenfarong/Downloads/demo(1).html
```

这种方式更适合 HTML 旁边还有图片、CSS 等相对路径资源的情况。

## 命令行转换

```bash
python3 server.py convert "/Users/wenfarong/Downloads/demo(1).html" \
  --output /Users/wenfarong/Documents/tmp/demo.pdf
```

分页模式：

```bash
python3 server.py convert input.html --mode paged --paper A4 --margin 12mm
```

常用参数：

- `--viewport-width 1261`：浏览器渲染窗口宽度。报告宽度异常时可调整。
- `--wait-ms 5000`：等待图表和脚本渲染的时间。
- `--height-padding 8`：单页长 PDF 的高度余量百分比，避免 Chrome 临界分页。

## 注意

HTML 会在本机 Chrome 中执行脚本。只转换你信任的文件。

工具会把 `cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js` 自动替换为本地 `assets/echarts.min.js`，避免导出时网络不稳定导致图表空白。
