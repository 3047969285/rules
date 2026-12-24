---
name: game-reference-modeling
description: 制作、优化与评审可编辑三维资产，含无图原创、参考图还原、批量变体、Blender 建模、参数化 CAD、GLB 导出、精灵帧与游戏内外观偏差。不用于平面绘画、统计建模、模型训练或纯玩法代码。
---

# 三维资产制作与参考图还原

处理用户指定的对象和版本。独立建模核对可编辑源件和要求的导出格式。游戏资产先追到真实加载路径、材质覆盖、坐标系和玩家镜头。不跨项目沿用原稿、风格、发布方式和权限。只评审就指出可见偏差与依据，不改资产。明确局部修改或先看草稿时遵守边界。

## 修改起点与范围

先找到指定的可编辑源件，核实实际加载版本。未指定时，在当前项目内按同一目标比较已有成果，选择最接近目标、依赖完整的版本。缺少依据时检查可用文件与渲染，不能凭版本号、时间或面数认定优劣。

保护选定源件及依赖，在可回退副本上改。允许大幅调整关联结构，保留已达标部分。确认原结构妨碍目标时，先验证必要范围的替换效果，再接回原有绑定、材质和动作。用户明确要求另起新稿时遵从。

## 按成品选最快的合适做法

- 先看最终会看到什么。按目标镜头、交互和交付格式安排精度。没有参考图时根据用途与指定风格直接设计，不要求用户先补三视图。遵守用户与项目指定的工具和源文件格式。可用其他本地软件协作，合格的现有工具优先。换工具不改变授权，不能自行上传素材、开通付费服务或交付失去编辑能力的替代品。
- 有尺寸配合的外壳、孔位和螺纹可用 CadQuery 或 FreeCAD，以共同基准和少量尺寸驱动变化，保留参数源。曲线扫掠做管线，旋转剖面做车削件，阵列、镜像或几何节点做重复结构。角色常用授权基网或雕刻，按需要重拓扑，关节、眼睑和嘴角用动作验收。别让拼接基础体代替连续曲面。
- 同系列只做一套可编辑母版，把尺寸、间距、材质和随机种子集中。批量先看代表件，再生成其余变体并抽看极值。相同零件共享网格和材质，只改单件时先隔离它的差异。脚本可用 `Mesh.from_pydata` 或 BMesh 一次造形，复用 `mesh` 数据并批量链接对象，在读取求值结果前统一更新，减少逐件切换模式和重复导入。保留独立运动与交互需要的对象。
- 迭代只重算受影响的部分。用低采样、小图或局部渲染查问题，关键改动后回看整体。把几何用在轮廓、接触、变形和能看见的厚度上。边缘倒角看高光宽度，细纹用材质或烘焙，近景检查法线、UV 拉伸和接缝。有性能瓶颈时分开计时，优先优化耗时最多的环节。
- 只在交付副本按需应用修改器、实现实例或压缩。确认目标加载器支持所用扩展。共享网格、GPU 实例化与合并物件效果不同，检查重导后有无缺件、材质串色、枢轴偏移或动作丢失。GLB 可在本地用 Khronos glTF Validator 查结构和依赖，再实际打开看效果。

## 参考图与成品复验

- 有参考时打开用户原图，核对版本、视角和最能认出对象的特征。区分要求还原的内容和允许发挥之处。三视图与特写有出入时，按指定视图锁定比例，用近照核对细节。背面、遮挡和绝对尺寸缺少依据时标明估计，先完成可判断的部分。
- 固定比对条件。正交图用同一标尺、地面和中轴，实拍按透视、已知长度和焦距匹配机位。固定姿态、表情、光照与动画帧。先排除相机、姿态、单位及导入造成的假差异，不靠改变构图掩盖形体问题。
- 先在目标镜头看整体。用低成本预览检查轮廓、比例和体积，换角度确认厚度与结构，再处理辨识特征、细节和材质。轮廓有误就回到形体，避免继续精修错误基础。
- 关键改动后实际打开最新渲染。按图还原时同条件并排检查参考、起点与候选。以参考判定剩余差距，以起点检查是否退步。优先解决影响整体的偏差，改一处后复验关联视角和动作。没有参考时以用途、目标镜头和已确认要求验收。
- 停滞就重查起点、取景和建模假设。保留有效改进，撤回退步部分。未经验证的替代稿不得覆盖原件或扩散到后续工序。在本轮自主完成修改、复验与交付，尊重明确的阶段边界。仅在存在真实阻碍时说明缺口，继续不受影响的工作。
- 按要求导出后在空场景重导核对。用于游戏时再看真实加载的材质、动作及玩家视角，另验眨眼、转身等运动。有参考时交付同机位对照，说明剩余差异与推断处。指定原图不可见、不能渲染或缺少关键视角时，明确哪些判断还做不了，尽量完成其他部分。不要把脚本成功、面数或进步幅度当成达标。

## 按对象选择检查项

- **角色**　校准头身比、肩胯与重心，再依次核对颅顶、下颌折返、颈线、发际、瞳距、眼角斜率、鼻唇位置和耳朵。面部细节保留个人不对称。按头发生长方向做发束和碎发，检查侧面露额与耳廓。眼球、睑缘、唇缝应在转头和眨眼时仍贴合。衣物、饰品与发梢用代表动作检查穿插和离体。
- **建筑**　优先使用现场测量、带尺度的平面图、公开建筑足迹和同期照片。坐标原点、方位、镜像与单位转换只做一次。核对两个以上地标和一条已知长度，检查站位是否落在陆地、地板或建筑外。外轮廓正确后再做结构开间、楼层、窗洞进深、楼梯、屋顶、檐口和排水。保留地图署名。记录估算依据和仍缺证据的部分。
- **道具与空间**　扫描件的原点经常偏离物体。先设置旋转和比例，再用变换后的最低点放在支撑面上。杯、碟、壶盖等嵌套接触根据剖面调整。用可触达的实物承载原来的交互标签，复查视线、碰撞、开门、落座和行走通道。保留剧情与教学需要的内容。
- **材质与光照**　用中性漫射光和游戏内主光各看一遍。底色贴图使用匹配的颜色空间，法线、粗糙度和遮蔽数据按数据纹理读取。核对目标引擎的切线方向、法线绿通道、色调映射和曝光。检查接触阴影、逆光发丝、肤色接缝及不同距离的纹理清晰度。低模、LOD 与贴图预算依据目标设备的实测结果调整。

## 交给当前游戏的方式

若项目已有导入方式，优先复用。跨项目复用的是核对方法，用户给某款游戏的原稿和授权仅限该项目。为新工程选择路径时，可按入口查阅下列文档。

- [Unreal 骨骼网格](https://dev.epicgames.com/documentation/en-us/unreal-engine/fbx-skeletal-mesh-pipeline-in-unreal-engine)　检查导入单位和朝向、参考姿势、根骨、骨架重用及材质槽顺序。取实际关卡内的角色组件，核对运行时材质实例、碰撞和动画。检查阴影、天空背景和远裁剪面，避免背景建筑压住新地标。
- [Unity 模型导入](https://docs.unity3d.com/6000.0/Documentation/Manual/FBXImporter-Model.html)　用一米标尺检查缩放，检查轴变换、法线、骨架和预制体上的覆盖。进入实际场景，记录目标平台加载的网格、动作和纹理。
- [Godot 场景导入](https://docs.godotengine.org/en/stable/tutorials/assets_pipeline/importing_3d_scenes/available_formats.html)　可先用 GLB 测试骨架、形态键、材质与背面剔除。分离式 glTF 要同时保留二进制缓冲和纹理。至少在实际实例场景中切换一次动作。
- [Three.js 模型加载](https://threejs.org/docs/pages/GLTFLoader.html)　按游戏实际使用的 URL 回读 GLB，区分源资源与构建目录。复用加载器、解码器和模型克隆方式，记录选用的场景与骨架，检查重染色、纹理方向和大小写。求值[动画](https://threejs.org/docs/pages/AnimationMixer.html)并更新世界矩阵后再用 [Box3](https://threejs.org/docs/pages/Box3.html) 核对包围盒。区分一整组道具的总范围和单件尺寸。浏览器或真机里的动作和光照需另行复验。
- [Flame 组件定位](https://docs.flame-engine.org/latest/flame/components/position_component.html)　二维游戏用三维模型出精灵帧时，按既有画布、视角和脚底锚点导出。检查裁边、透明边缘、方向、每帧时长和碰撞框，在游戏里测着地、翻转和循环。原有二维资产足够时保留原流程。

## 可选本地工具

在命令行用独立 Blender 后台进程运行 [audit_model.py](scripts/audit_model.py)，读取本机授权的 FBX、GLB、glTF 或 Blender 文件。传入的路径都属于当前项目。仅输出统计，不保存或覆盖场景。

```sh
"$BLENDER" --background --factory-startup --disable-autoexec --offline-mode --python-exit-code 1 --python "$SKILL_DIR/scripts/audit_model.py" -- "$MODEL" --frame 1
```

`BLENDER` 是本机 Blender 可执行文件，`SKILL_DIR` 是本技能目录，`MODEL` 是已核对的源文件。需要检查尺寸时同时给出 `--height-m` 和 `--tolerance-m`。脚本按指定帧中网格和能求值成面的曲线、曲面及文字计算世界包围盒，列出面数、UV、材质、骨架和依赖。它不检测穿模、面部神态、光照或实时帧率。外部图片或动画文件变化后另行核验摘要。GLB 或 FBX 的比例还要到目标引擎回量。

## 同尺度三视图

要复核轮廓时，可用 [render_views.py](scripts/render_views.py) 在新建的临时场景中渲染灰模。先用上一节的统计确认模型的最大边长和朝向。给多版模型同一个 `--span-m`，数值要比每版的最大边长都大，每次选一个不存在的输出目录。

```sh
"$BLENDER" --background --factory-startup --disable-autoexec --offline-mode --python-exit-code 1 --python "$SKILL_DIR/scripts/render_views.py" -- "$MODEL" --out "$NEW_DIR" --front=-Y --span-m 2.1 --pixels 1024 --frame 1
```

示例取景宽度为 2.1 米。省略取景宽度时按本次包围盒自动留白。正面为相机所在的方向，可用 `-Y`、`+Y`、`-X`、`+X`，上方固定为 Z 轴正向。对齐模型中心后生成 `front.png`、`side.png`、`back.png`，核对 `views.json` 的源模型摘要、帧号、镜头方向和米制范围。透明面片在灰模里会显示为实心。场景里有摄影棚地面等无关布景时，两个脚本都可用 --exclude "对象全名" 逐个排除并记录。先核对对象，不能省略模型部件或因对照不利而排除。共享网格的普通对象可直接核对。集合实例和几何节点未实现的实例可能漏算，在原场景核验，必要时只在检查副本中实现实例。粒子毛发、材质透明度和游戏内变形另验。保留原模型与原始构图的彩色截图。

多轮复拍时对后续各版使用同一份基准 `views.json`。基准取自选定的起始版本或同一坐标系下对齐过的参考模型。只给一张照片时仍需直接对照照片。不要把首次灰模当成原图。

```sh
"$BLENDER" --background --factory-startup --disable-autoexec --offline-mode --python-exit-code 1 --python "$SKILL_DIR/scripts/render_views.py" -- "$MODEL" --out "$NEW_DIR" --match "$BASE_DIR/views.json"
```

`--match` 固定基准中心、比例、视角、帧号和分辨率，不能同时指定其他拍摄参数。基准目录须保留三张透明灰模图。新生成的记录含各视图文件摘要，复拍时核对拍摄范围、排除对象与图像是否一致，保留对照来源。旧记录缺少图像摘要时手动核对来源。结果 `views.json` 按视图给出轮廓交并比及相对基准按左、上、右、下顺序排列的边界偏移像素，右和下为正。取景放不下时先核实单位与位置，确需扩大取景就把各版一起重拍。自动居中的单次预览不能证明尺寸或落点一致。

## 延伸资料

- [Blender 管件生成](https://github.com/blender/blender-addons/blob/main/add_mesh_extra_objects/add_mesh_pipe_joint.py)与[依赖图示例](https://github.com/blender/blender/blob/main/doc/python_api/examples/bpy.types.Depsgraph.6.py)可查批量造形和实例变换。
- [CadQuery](https://github.com/CadQuery/cadquery)用于尺寸驱动的硬表面，[RetopoFlow](https://github.com/CGCookie/retopoflow)用于沿高模表面重拓扑。
- [blender-modeler](https://github.com/calebrisc/blender-modeler)可参考几何测量与多视角检查。[glTF Transform](https://github.com/donmccurdy/glTF-Transform/blob/main/packages/functions/src/instance.ts)和[glTF Validator](https://github.com/KhronosGroup/glTF-Validator)可查网格复用、实例扩展和格式验证。

- [Blender Game Skills 的参考图建模流程](https://github.com/majidmanzarpour/blender-game-skills/blob/main/skills/blender-image-to-3d/SKILL.md) 提供分阶段比对的例子。
- [实物参考建模](https://github.com/colinurbs/claude-modeling-skills/blob/main/skills/reference-modeling/SKILL.md) 可用于检查遮挡处和透视导致的比例偏差。
- [场景单位与原点](https://github.com/EL4CTEO/blender-skills/blob/main/skills/blender-scene-setup/SKILL.md)、[材质通道](https://github.com/EL4CTEO/blender-skills/blob/main/skills/blender-pbr-materials/SKILL.md) 和 [拓扑与 UV](https://github.com/EL4CTEO/blender-skills/blob/main/skills/blender-retopology-uv/SKILL.md) 用来排查跨引擎差异。
- [Epic 面部采集指南](https://dev.epicgames.com/documentation/metahuman/metahuman-animator-identity-take-guidelines-in-unreal-engine) 可供有真人表演参考的项目选择中性帧。

这些公开资料只用作技术参考，技能可离线使用。
