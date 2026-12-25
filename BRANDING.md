# Bloodhound brand guide

<p align="center">
  <img src="assets/brand/logo.png" alt="Bloodhound logo: a red pixel skull dripping blood, beside the word bloodhound" width="640" />
</p>

**Tagline:** Every match leaves a trail.

**Description:** A Counter-Strike 2 demo parser and spatial engine, about 100× faster than awpy. Written in Blood.

## The idea

A demo holds millions of traces: positions, shots, sightlines and kills. Bloodhound follows them and finds what matters. The brand is dark, blunt and precise. The skull carries the menace, so the words can stay plain.

## Name

- Write **Bloodhound** in sentences and `bloodhound` for the command, the package and the logo.
- On first mention, write "Bloodhound for CS2" or "Bloodhound, the CS2 demo parser". BloodHound is also a well-known Active Directory security tool.

## Logo

| Use | File |
| --- | --- |
| Main logo, with background | [logo.svg](assets/brand/logo.svg), [logo.png](assets/brand/logo.png) |
| Main logo, transparent | [for dark backgrounds](assets/brand/logo-on-dark.svg), [for light backgrounds](assets/brand/logo-on-light.svg) |
| Skull only | [red](assets/brand/mark.svg), [bone](assets/brand/mark-bone.svg), [black](assets/brand/mark-black.svg) |
| Lettering only | [wordmark.svg](assets/brand/wordmark.svg) |
| App icon or avatar | [app-icon.svg](assets/brand/app-icon.svg), [app-icon.png](assets/brand/app-icon.png) |
| 16 to 64 px | [favicon.svg](assets/brand/favicon.svg) and PNGs. This skull is simplified and has no drips. |

The red skull is the primary logo. It is always flat, in one colour.

**Do**

- Leave clear space of at least three logo pixels on every side.
- Scale by whole multiples of the pixel grid where you can, so the edges stay sharp.
- Switch to the favicon skull below 64 px.

**Don't**

- Smooth, outline, rotate, stretch or add effects to the logo.
- Rearrange the drips or recolour individual pixels.
- Use Valve's artwork or the Counter-Strike logo, or suggest that Valve or the Blood project endorses Bloodhound.

## Colour

| Name | Hex | Use |
| --- | --- | --- |
| Blood | `#dc1f3a` | The skull, and the single most important thing on a page |
| Black | `#0e0e0e` | Backgrounds, and text on light backgrounds |
| Bone | `#f1ede4` | Lettering, and text on dark backgrounds |

Blood on Black has a contrast ratio of about 4:1, so use it for large text and graphics, not body copy. The red and black match Blood's own icon.

## Type

The pixel lettering is only for the logo. Set headings and body text in the platform's sans-serif font, and commands and numbers in its monospace font.

## Voice

Plain, exact and confident. Give the measurement and how it was taken.

| Write | Not |
| --- | --- |
| Parses a 248 MB demo in 30.4 ms on an M5 Max. | Rips demos to shreds. |
| Could not read `match.dem`: file is truncated. | The hound lost the scent. |

Keep commands, dataset names, APIs and errors literal: `dump`, `kills`, `snapshots`. The theme belongs in artwork, the tagline and release posts.

## Rebuilding the files

Every asset comes from the pixel grid in [grid.py](assets/brand/src/grid.py).

```sh
cd assets/brand/src
python3 build.py  # needs rsvg-convert
```
