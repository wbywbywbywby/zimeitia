# 创作工作台

## 使用本机 PostgreSQL

按[服务端说明](../server/README.md#一次装好)配置本机数据库。双击项目根目录的 `start-postgres.bat`，或在 PowerShell 运行：

```powershell
.\start-postgres.bat
```

打开 [PostgreSQL 创作工作台](http://127.0.0.1:5174/)，新建项目并等候选题。关掉标签页后，用同一个浏览器访问同一地址。工作台会打开上次的项目，并从服务端读取当前进度和待办，可继续选题、审稿或预览。本机测试发布模式下可留空访问凭据。配置了访问凭据时，重开标签页后重新填写即可继续。

## 使用模拟服务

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
