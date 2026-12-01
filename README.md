# richman

个人金融终端。

## 使用 Docker Compose 启动

启动 Docker Desktop 或 Docker Engine，并确认已安装 Docker Compose v2。以下命令从仓库根目录执行。

```sh
docker compose up --build
```

容器启动后，在本机浏览器打开 [http://127.0.0.1:18080](http://127.0.0.1:18080) 查看项目首页。

按 `Ctrl+C` 停止服务。用以下命令移除容器和网络。

```sh
docker compose down
```
