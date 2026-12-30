# Third-party model notices

## Local icon models

- [Dekho UI CLIP](https://huggingface.co/shikhar-cs-eng/dekho-ui-clip) is derived from Apple's MobileCLIP2-S2 checkpoint and is subject to the Apple Machine Learning Research Model License Agreement. Install the release using `scripts/install_dekho_ui_clip.py`.

## UI-TAG YOLO11s UI detector

Munshi uses an ONNX export of `uitag-yolo11s-ui-detect-v1`. The [model publisher](https://huggingface.co/swaynehales/uitag-yolo11s-ui-detect-v1) identifies the weights as AGPL-3.0, correcting an earlier MIT label. The base Ultralytics YOLO11 weights are AGPL-3.0. See `assets/models/uitag_yolo_ui_license.txt` for the license text. The training dataset is GroundCUA, listed as MIT by the model publisher.

The model was trained on the GroundCUA dataset. Please cite:

```bibtex
@article{groundcua2025,
  title={GroundCUA: Ground Truth for Computer Use Agents},
  author={ServiceNow Research},
  year={2025}
}
```

## MobileNet app readiness classifiers

- MobileNet-v4 Conv-Small uses the [timm ImageNet checkpoint](https://huggingface.co/timm/mobilenetv4_conv_small.e2400_r224_in1k) by Ross Wightman. Munshi exports the weights to ONNX and adds input normalization. See `assets/models/mobilenet_v4_small_license.txt` for the Apache 2.0 license.

## Multilingual E5 Small

Munshi uses the [Multilingual E5 Small](https://huggingface.co/intfloat/multilingual-e5-small) text encoder for on-device command recognition. The upstream model is MIT licensed. The local intent model pack uses [Xenova’s quantized ONNX export](https://huggingface.co/Xenova/multilingual-e5-small/tree/761b726dd34fb83930e26aab4e9ac3899aa1fa78) with Munshi’s intent classifier.

## Noto fonts

Munshi bundles Noto Sans, Noto Sans Devanagari, Noto Sans JP and Noto Sans KR, distributed under the SIL Open Font License 1.1. Copyright and license texts are included in `assets/fonts/ofl_*.txt`.

## Simple Icons

The GitHub, Hugging Face and LinkedIn icons come from [Simple Icons](https://simpleicons.org/), distributed under CC0 1.0. See `assets/icons/simple_icons/simple_icons_license.txt`.

## Lucide

Munshi's interface icons come from [Lucide](https://lucide.dev/), distributed under the ISC license. See `assets/icons/lucide/lucide_license.txt`.

## PySide6-Shadcn-Widgets

Munshi uses PySide6-Shadcn-Widgets, copyright the contributors, under the MIT license.

MIT License

Copyright (c) 2026 jesus manuel juarez chavez

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
