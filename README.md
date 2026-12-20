![惠惠大陆大冒险 · AstrBot 群聊养成游戏](docs/images/banner.png)

<div align="center">

[![最新版本](https://img.shields.io/github/v/release/AkihaZhang/astrbot_plugin_megumi_adventure?label=Release&color=815479)](https://github.com/AkihaZhang/astrbot_plugin_megumi_adventure/releases/latest)
[![测试](https://github.com/AkihaZhang/astrbot_plugin_megumi_adventure/actions/workflows/test.yml/badge.svg)](https://github.com/AkihaZhang/astrbot_plugin_megumi_adventure/actions/workflows/test.yml)
![AstrBot 4.16 至 4.x](https://img.shields.io/badge/AstrBot-4.16%2B-446d89)
![OneBot v11](https://img.shields.io/badge/OneBot-v11-458272)

**[下载安装包](https://github.com/AkihaZhang/astrbot_plugin_megumi_adventure/releases/latest)　·　[完整指令](docs/guide.md#指令)　·　[伙伴图鉴](docs/images/gallery.jpg)　·　[更新日志](CHANGELOG.md)**

</div>

在 QQ 群里发一句 `惠惠大陆大冒险`，遇见你的第一只惠惠。

把擅长智力的伙伴派去研究院，让力量强的伙伴帮忙盖房子。想去更远的地方，就带她们从北部门户区出发，一路探索到极点。每位玩家有独立图鉴，同群玩家共享建设进度和每周首领。

## 从第一抽开始

| 抽到伙伴 | 挑选队员 | 查看档案 |
| :---: | :---: | :---: |
| [![十连结果](docs/images/multi.jpg)](docs/images/multi.jpg) | [![按智力排列的五维列表](docs/images/list.jpg)](docs/images/list.jpg) | [![魔女惠惠详情](docs/images/detail.jpg)](docs/images/detail.jpg) |
| `惠惠十连` | `我的惠惠 智力` | `惠惠详情 #1` |

重复相遇默认会点亮星迹，从 A 逐步成长到 SSS。喜欢某张立绘，可以发 `惠惠立绘 #1` 单独保存。把示例里的 `#1` 换成你在列表里看到的编号。

[查看每种伙伴的稀有度与属性倾向 →](docs/guide.md#变体稀有度与属性倾向)

<details>
<summary><b>展开看全部 40 种惠惠</b>　含节日限定与隐藏款</summary>

![惠惠大陆伙伴图鉴](docs/images/gallery.jpg)

</details>

## 再次遇见她，怎么选？

星海魔导已经在队里了。这次遇见的她，智力和速度都到 10，力量却少了 1 点。你可以把她留在原位，等研究院需要人手时再决定。

| 对照同星级五维 | 重铸后挑选 | 攒碎片升星 |
| :---: | :---: | :---: |
| [![星海魔导资质对比](docs/images/stars.jpg)](docs/images/stars.jpg) | [![星海魔导重铸预览](docs/images/reroll.jpg)](docs/images/reroll.jpg) | [![每周星辉来源](docs/images/shards.jpg)](docs/images/shards.jpg) |
| `惠惠资质 #2` | `惠惠重铸 #2` | `惠惠星辉` |

五维只升不降时自动继承，有升有降就保存候选。满星仍可比较，重铸生成候选时才收费。发 `惠惠资质列表` 查看待选伙伴。

[查看星迹成长、候选操作和每周碎片来源 →](docs/guide.md#星迹与资质)

## 先去哪里冒险？

<table>
<tr>
<td width="52%"><a href="docs/images/map.jpg"><img src="docs/images/map.jpg" alt="14 个地区与实时派遣状态"></a></td>
<td>

**今天去丰收日地区**

发 `惠惠地图` 找金色地名。蓝色代表派遣中，橙色代表可以收获。

**挑一位伙伴出发**

发 `惠惠派遣推荐` 看成功率，或用 `惠惠自动派遣` 让空闲伙伴各自出发。

**回城后继续探索**

发 `惠惠一键收获 再派遣` 领完奖励，再沿原路线出发。

[查看各地属性与解锁条件 →](docs/guide.md#惠惠大陆)

</td>
</tr>
</table>

## 和群友共建一座城

| 想做什么 | 先发这条指令 | 可以一起做的事 |
| --- | --- | --- |
| 盖房子 | `惠惠共建` | 从主基地起步，逐步解锁农场、学院和酒馆 |
| 研究科技 | `惠惠研究院` | 给课题投票，派智力高的伙伴去研发 |
| 培养伙伴 | `惠惠互动 #1` | 提升羁绊，逐步解锁台词和专属档案 |
| 接力远征 | `惠惠远征` | 在远征基地查看路线，和群友一起攒分领奖 |
| 挑战首领 | `惠惠BOSS` | 查看本周弱点，发 `惠惠讨伐` 自动组队 |

[领域预览](docs/images/domain.jpg) · [领域经营](docs/guide.md#领域扩建与经营) · [科技树](docs/guide.md#惠惠研究院) · [每周世界首领](docs/guide.md#每周世界首领) · [养成规则](docs/guide.md#冒险等级与伙伴羁绊)

## 安装到 AstrBot

支持 **AstrBot 4.16 至 4.x** 和 **OneBot v11（aiocqhttp）**。卡片和地图默认在本机生成，数据库按群隔离。

1. 在 [Releases](https://github.com/AkihaZhang/astrbot_plugin_megumi_adventure/releases/latest) 下载名为 `astrbot_plugin_megumi_adventure-v版本号.zip` 的安装包。
2. 打开 AstrBot 的「插件管理」，选择「安装插件 → 从文件安装」，上传 ZIP。
3. 由群主或管理员在目标群发送 `惠惠管理 开启`。也可以在插件配置中填写群号白名单。
4. 在群里发送 `惠惠帮助`，查看玩法目录。

升级前可由 AstrBot 管理员发送 `惠惠管理 备份`。更新时保留原数据目录，已启用群会按现有配置收到版本公告。

[自定义立绘](docs/guide.md#立绘和五维) · [管理员工具与备份](docs/guide.md#运维) · [开发与测试](docs/guide.md#开发与验证) · [反馈问题](https://github.com/AkihaZhang/astrbot_plugin_megumi_adventure/issues)
