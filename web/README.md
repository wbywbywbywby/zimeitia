# 创作工作台

在项目根目录启动模拟服务和 Vue 前端。首次使用先安装前端依赖。

```powershell
npm --prefix web ci
```

分别在两个终端运行以下命令。前端默认连接本机 8000 端口。模拟服务使用其他端口时，在启动前端的终端先设置 `$env:VITE_API_ORIGIN` 为实际服务地址。

```powershell
cd server
.\.venv\Scripts\python.exe scripts\run_mock.py
```

```powershell
npm --prefix web run dev
```

打开 [创作工作台](http://127.0.0.1:5173/)。启用个人凭据时，在侧栏「访问凭据」填写操作人编号和 API Key，点击「保存凭据」。共享密钥模式只填 API Key。本地模拟未配置鉴权时可留空。

凭据只存当前标签页的 `sessionStorage`，刷新可恢复，关闭标签页或点击「清除凭据」后失效。手改草稿也保存在当前标签页。浏览器的 `localStorage` 只记录当前项目 ID 和最近使用的品牌 ID。
