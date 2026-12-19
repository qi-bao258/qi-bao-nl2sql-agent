# 电商问数工作台功能截图

[项目首页](../../README.md) · [工作台使用指南](../workspace-guide.md) · [指标口径](../metric-semantics.md)

> 截图来自本地前端的隔离演示会话。图表和表格使用仓库自带的样例数仓与评测 SQL 计算，执行流程、结果解读和归因文案为演示回放。

[登录与使用说明](#登录与使用说明) · [从提问到追问](#从提问到追问) · [图表与明细](#图表与明细) · [核对查询过程](#核对查询过程) · [会话与数据管理](#会话与数据管理) · [移动端](#移动端)

## 登录与使用说明

首次使用时，先看快速入门，再搜索要分析的指标，确认计算口径。

### 登录页

![登录页](workspace-login.png)

### 注册分析师账号

![开放注册时的注册页](workspace-register.png)

### 工作台首页

![工作台首页](workspace-home.png)

### 快速入门

![快速入门](workspace-start.png)

### 账号与模型

「使用说明」按当前角色展示内容。下图为管理员视图，分析师页面不提供管理按钮。

![管理员使用说明](workspace-accounts.png)

### 用户管理

管理员可创建分析师或管理员，并在下方成员列表核对角色。

![成员创建表单和成员列表](workspace-members.png)

### 删除成员

删除前核对目标账号，输入当前操作者的管理员密码。图中仅展示确认步骤。

![删除成员确认](workspace-delete.png)

### 工作台模型配置

主模型与轻量模型使用同一服务地址，可选择共用密钥或分别填写。

![工作台模型配置](workspace-models.png)

### 搜索指标口径

![搜索指标口径](workspace-guide.png)

### 常见问题

![常见问题](workspace-faq.png)

## 从提问到追问

用组合提问补全问题。拿到结果后，可以在同一会话中继续追问，或查看指标变化的归因分析。

### 组合提问

![组合提问](workspace-builder.png)

### 问数结果与柱状图

![问数结果与柱状图](workspace-results.png)

### 多轮追问

![多轮追问](workspace-followup.png)

### 归因分析

![归因分析](workspace-diagnosis.png)

## 图表与明细

用折线图查看时间趋势，用饼图比较构成。需要核对明细时，可筛选、排序并导出 CSV。

### 趋势分析

![趋势分析](workspace-trend.png)

### 占比分析

![占比分析](workspace-pie.png)

### 表格筛选、排序与导出

![表格筛选、排序与导出](workspace-filter.png)

## 核对查询过程

展开执行流程查看各步骤，再对照 SQL 检查时间范围、分组字段和过滤条件。

### 执行流程

![执行流程](workspace-flow.png)

### 查看 SQL

![查看 SQL](workspace-sql.png)

## 会话与数据管理

从历史记录继续分析，收藏常用问题。管理员可在数据总览中下载模板并导入数据。

### 历史会话

![历史会话](workspace-history.png)

### 我的收藏

![我的收藏](workspace-favorites.png)

### 数据总览与导入

![数据总览与导入](workspace-data.png)

## 移动端

<img src="workspace-mobile.png" width="32%" alt="手机首页">
<img src="workspace-drawer.png" width="32%" alt="会话侧栏">
<img src="workspace-chat-mobile.png" width="32%" alt="手机问数结果">
