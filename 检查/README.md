# 色纱缺陷检测（相机视觉）

自动识别流水线上移动的色纱，检测 **较大斑点(spot) / 色差(color_diff) / 污渍(stain)**，
并输出每根色纱与缺陷的 **LAB** 值及 ΔE，给出 PASS/FAIL 判定。

## 原理
1. 取帧 →（可选灰度世界白平衡 / 高斯降噪）
2. BGR → **LAB (D65)**（见 `yarn_insp/color.py`）
3. **自动识别色纱**：用大核中值估计背景（纱线相对背景是稀疏细条，中值≈背景），
   计算像素与背景的 LAB 距离得到前景，再经形态学去噪 + 连通域分析，按面积/长宽比过滤出细长纱带
4. **缺陷检测**（`yarn_insp/defects.py`）：
   - 参考色 = 纱带 LAB 中位数
   - 局部基线 = LAB 中值滤波；偏差 `dev = 像素 - 局部基线`
     - `ΔL*` 明显为负（变暗）且面积大 → **污渍 stain**
     - `(Δa*,Δb*)` 色度偏差大 → **斑点 spot**
     - 否则整体偏差大 → **色差 color_diff**
   - 分段色差：沿纱带长度切片，逐段与参考色比 ΔE，连续超阈段判色差
   - 面积 ≥ `min_defect_area` 才算“比较大的”缺陷；存在即判 **FAIL**
5. 输出：控制台 + `results.csv`（汇总）+ `results.jsonl`（明细）+ 缺陷帧标注图

## 运行
```bash
pip install -r requirements.txt

# 无相机：用仿真样图端到端测试（生成 samples/sample_yarn.png）
python tools/gen_sample.py
python main.py --source sample --output out

# 摄像头（索引 0）
python main.py --source 0

# 图片 / 视频
python main.py --source samples/sample_yarn.png
python main.py --source line.mp4
```
实时画面按 `q` 退出。

## 调参（`config.yaml`）
- `background.fg_threshold`：色纱与背景分离灵敏度，调小更灵敏
- `background.image`：提供一张**无纱背景图**可显著提升稳定性（最优方案）
- `yarn.min_area / min_aspect`：色纱最小面积与细长比，过滤误检
- `defect.min_defect_area`：多大算“比较大的”缺陷
- `defect.spot_dab_thr / stain_dl_thr / color_diff_thr`：斑点/污渍/色差判定阈值
- `preprocess.enable_white_balance`：光源有色偏时开启

## 接入真实相机
`yarn_insp/sources.py` 默认用 OpenCV `VideoCapture`（兼容 USB 摄像头及部分工业相机）。
若使用 GigE/海康/大华等 SDK，可在 `make_source` 中替换为对应取帧逻辑，返回 BGR 帧即可，
后续检测流程无需改动。`results.OutputWriter` 也可替换为把判定结果推给 PLC/IO（如 GPIO、Modbus）。

## 文件结构
```
main.py                  入口
config.yaml              可调参数
yarn_insp/
  color.py               BGR→LAB(D65)、白平衡、CIEDE2000
  yarn_detect.py         自动识别色纱
  defects.py             斑点/污渍/色差检测 + LAB 输出
  pipeline.py            流水线编排
  visualize.py           画面标注
  results.py             CSV/JSONL/控制台输出
  sources.py             相机/视频/图片/样例数据源
  utils.py               工具
tools/gen_sample.py      仿真样图生成
```
