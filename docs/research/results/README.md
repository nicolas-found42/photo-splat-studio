# What the splats look like in Blender

Each row shows a held-out photo beside renders of the same exported Gaussian PLY from the same camera. These are research checkpoints on an Apple M5 Pro. Processing new photographs with the app can produce different results.

## Object

![Held-out bowl photos compared with Brush and Blender renders](bowl-comparison.jpg)

Four views of a bowl reconstructed from 47 other photos. The rim and food stay recognizable. Blender EEVEE loses some contrast along the rim. Mean PSNR across the four views was 23.83 dB in Brush and 20.61 dB in EEVEE. [Per-view measurements](bowl-scores.json)

## Room

![Held-out room photographs compared with Brush and Blender renders](room-comparison.jpg)

The worker recovered 108 of 117 training cameras. Walls and furniture remain soft. Seven of nine EEVEE test renders finished within the per-view time limit. The two missing views also timed out in fresh lower-sample renders. Across the seven matched views the mean was 21.65 dB in Brush and 17.95 dB in EEVEE. All nine native Brush views averaged 21.87 dB. [Per-view measurements](room-scores.json)

## Room through the product worker

![Held-out lounge views and corresponding product renders in Blender](lounge-product.jpg)

The Standard worker processed 62 previously undistorted photos from the Eyeful Tower lounge room with the network disabled. It estimated its own cameras, registered 61, and produced 11,686 splats in 85.68 seconds on an Apple M5 Pro. All ten independently localized held-out views rendered in Blender 5.3.1. They averaged 19.80 dB PSNR. The doorway, colored wall and seating area remain recognizable. Chair edges and reflective surfaces lose detail. An additional 27-photo raw fisheye capture failed at registration. [Per-view measurements](lounge-product-scores.json) · [Official Eyeful Tower dataset](https://github.com/facebookresearch/EyefulTower)

## One photograph

![Near-view motion of a single-photo depth projection for the bowl and the room](photo-parallax-comparison.png)

Moving the camera away from the original viewpoint reveals gaps at foreground edges. One photograph contains no recorded view behind the bowl rim or the chair. The app labels this mode as a limited-view preview.

## Image credits

The bowl photos come from promc’s CC0 reconstruction-scenes collection. The comparisons resize the source photographs and show reconstructions derived from them. [Pinned dataset](https://huggingface.co/datasets/promc/reconstruction-scenes/tree/bb2ec30fd17ffb65e24ab40e713517d0c65de41b/chili-salmon-bowl) · [CC0 dedication](https://creativecommons.org/publicdomain/zero/1.0/)

Room imagery comes from the Eyeful Tower playroom_small and lounge_room scenes by Meta Platforms, Inc. and affiliates. The comparison uses derived photographs and renderings under the included MIT license. [Dataset](https://github.com/facebookresearch/EyefulTower) · [Copyright and license](EyefulTower-LICENSE.txt)

## Standard and High on the same bowl capture

![Four held-out bowl photos beside Standard and High renders from the same Blender cameras](quality-comparison.jpg)

On the same calibrated training map, Standard wrote 13,352 splats after 4,000 steps. High wrote 75,820 after 12,000 steps, about 5.7 times as many. The four held-out Blender renders averaged 20.15 dB for Standard and 20.64 dB for High. Two views improved and two scored slightly lower. More salmon and rim detail survived at the low angle. These photographed viewpoints show why the app offers both settings.
