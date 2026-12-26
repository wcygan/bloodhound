use std::collections::HashSet;
use std::io::Write;
use std::path::Path;
use std::time::Instant;

use awpy::geometry::VisibilityMesh;
use awpy::map_control::{
    Observer, Occluder, Params, Team, raycast_control, reachability_control, vision_control,
};
use awpy::nav::{Nav, PathWeight};
use awpy::{Control, MapControl, Parser};
use rayon::prelude::*;

fn time_ms<T>(label: &str, f: impl FnOnce() -> T) -> (T, f64) {
    let t0 = Instant::now();
    let res = std::hint::black_box(f());
    let ms = t0.elapsed().as_secs_f64() * 1000.0;
    println!("{label:<28} {ms:9.2} ms");
    (res, ms)
}

// Parse each projection on a fresh mapping and release its caches immediately.
fn time_projection<T>(path: &Path, label: &str, f: impl FnOnce(&Parser) -> T) -> T {
    let p = Parser::from_file(path).unwrap();
    time_ms(label, || f(&p)).0
}

// Match the Blood CLI's check stream. All counts are little-endian u64,
// IDs and f32 bits are u32, and tags, flags and ray results are bytes.
fn spatial_answers(
    areas: &[Option<u32>],
    paths: &[Vec<u32>],
    rays: &[bool],
    ticks: &[i32],
    modes: [&[MapControl]; 3],
) -> Vec<u8> {
    let mut out = Vec::new();
    out.extend_from_slice(&(areas.len() as u64).to_le_bytes());
    for id in areas {
        out.push(u8::from(id.is_some()));
        out.extend_from_slice(&id.unwrap_or_default().to_le_bytes());
    }
    out.extend_from_slice(&(paths.len() as u64).to_le_bytes());
    for path in paths {
        out.extend_from_slice(&(path.len() as u64).to_le_bytes());
        for id in path {
            out.extend_from_slice(&id.to_le_bytes());
        }
    }
    out.extend_from_slice(&(rays.len() as u64).to_le_bytes());
    out.extend(rays.iter().copied().map(u8::from));
    out.extend_from_slice(&(ticks.len() as u64).to_le_bytes());
    for tick in ticks {
        out.extend_from_slice(&tick.to_le_bytes());
    }
    for mode in modes {
        assert_eq!(mode.len(), ticks.len());
        for result in mode {
            out.extend_from_slice(&(result.areas.len() as u64).to_le_bytes());
            for area in &result.areas {
                out.extend_from_slice(&area.area_id.to_le_bytes());
                let label = match area.control {
                    Control::Ct => 0,
                    Control::T => 1,
                    Control::Contested => 2,
                    Control::Neutral => 3,
                };
                out.push((label << 2) | u8::from(area.ct) | (u8::from(area.t) << 1));
            }
            for value in [
                result.ct_fraction,
                result.t_fraction,
                result.contested_fraction,
                result.neutral_fraction,
                result.net_control,
            ] {
                out.extend_from_slice(&value.to_le_bytes());
            }
        }
    }
    out
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if !matches!(
        (args.get(1).map(String::as_str), args.len()),
        (Some("bench"), 5 | 6) | (Some("dump"), 6)
    ) {
        eprintln!(
            "Usage: awpy-oracle bench <dem> <nav> <mesh> [check.bin] or dump <dem> <nav> <mesh> <out_dir>"
        );
        std::process::exit(1);
    }
    let mode = &args[1];
    let dem_path = Path::new(&args[2]);
    let nav_path = Path::new(&args[3]);
    let mesh_path = Path::new(&args[4]);

    if mode == "bench" {
        if args.get(5).is_some_and(|file| Path::new(file).exists()) {
            eprintln!("use a new file for spatial checks");
            std::process::exit(1);
        }
        println!(
            "=== Rust awpy 3.7.0 Baseline ({}) ===",
            dem_path
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("demo")
        );
        let event_counts = |v: &awpy::datasets::EventDatasets| {
            [
                v.kills.len(),
                v.damages.len(),
                v.bomb.len(),
                v.blinds.len(),
                v.shots.len(),
            ]
        };
        let projectile_counts =
            |v: &awpy::datasets::Projectiles| [v.grenades.len(), v.fires.len(), v.smokes.len()];
        let events = event_counts(&time_projection(dem_path, "event_datasets(ALL)", |p| {
            p.event_datasets().unwrap()
        }));
        let projectiles = projectile_counts(&time_projection(dem_path, "projectiles(ALL)", |p| {
            p.projectiles().unwrap()
        }));
        let item_count =
            time_projection(dem_path, "item_events", |p| p.item_events().unwrap()).len();
        let snap_count = time_projection(dem_path, "snapshots_every_64", |p| {
            p.snapshots_query(Some(64), &HashSet::new(), 0, i32::MAX)
                .unwrap()
        })
        .len();

        let p = Parser::from_file(dem_path).unwrap();
        // Both timers stop with the complete results still alive.
        let ((rounds, players, ed, proj, items, chat, econ, stats, snaps), full_ms) =
            time_ms("FULL_MATCH_ALL", || {
                let r = p.rounds().unwrap();
                let pl = p.players().unwrap();
                let ed = p.event_datasets().unwrap();
                let pr = p.projectiles().unwrap();
                let it = p.item_events().unwrap();
                let ch = p.chat().unwrap();
                let ec = p.round_economy().unwrap();
                let st = p.player_stats_from(&ed, &r, true);
                let sn = p
                    .snapshots_query(Some(64), &HashSet::new(), 0, i32::MAX)
                    .unwrap();
                (r, pl, ed, pr, it, ch, ec, st, sn)
            });

        drop(p);
        assert_eq!(events, event_counts(&ed), "event projection");
        assert_eq!(
            projectiles,
            projectile_counts(&proj),
            "projectile projection"
        );
        assert_eq!(item_count, items.len(), "item projection");
        assert_eq!(snap_count, snaps.len(), "snapshot projection");
        println!(
            "  counts: rounds={} players={} kills={} damages={} bomb={} blinds={} shots={} grenades={} fires={} smokes={} items={} chat={} econ={} stats={} snaps64={} full_ms={:.1}",
            rounds.len(),
            players.len(),
            ed.kills.len(),
            ed.damages.len(),
            ed.bomb.len(),
            ed.blinds.len(),
            ed.shots.len(),
            proj.grenades.len(),
            proj.fires.len(),
            proj.smokes.len(),
            items.len(),
            chat.len(),
            econ.len(),
            stats.len(),
            snaps.len(),
            full_ms
        );

        let (nav, _) = time_ms("nav_from_file", || Nav::from_file(nav_path).unwrap());
        let (vis, _) = time_ms("vis_from_file", || {
            VisibilityMesh::from_file(mesh_path).unwrap()
        });
        println!(
            "  nav: areas={} v={} | mesh: tris={}",
            nav.area_count(),
            nav.version,
            vis.triangle_count()
        );

        let mut by_tick: Vec<(i32, Vec<Observer>)> = Vec::new();
        for s in &snaps {
            if s.health <= 0 {
                continue;
            }
            let team = match s.side {
                Some("counter-terrorist") => Team::Ct,
                Some("terrorist") => Team::T,
                _ => continue,
            };
            let (Some(x), Some(y), Some(z)) = (s.x, s.y, s.z) else {
                continue;
            };
            let obs = Observer {
                pos: [x, y, z],
                team,
                crouched: s.is_crouched,
                blind: s.is_blinded,
                yaw: Some(s.yaw),
            };
            if by_tick.last().is_some_and(|(t, _)| *t == s.tick) {
                by_tick.last_mut().unwrap().1.push(obs);
            } else {
                by_tick.push((s.tick, vec![obs]));
            }
        }
        let mut tick_ids = Vec::new();
        let sample_ticks: Vec<&[Observer]> = by_tick
            .iter()
            .filter(|(_, o)| o.len() >= 8)
            .take(100)
            .map(|(tick, o)| {
                tick_ids.push(*tick);
                o.as_slice()
            })
            .collect();

        let pts: Vec<[f32; 3]> = snaps
            .iter()
            .filter_map(|s| Some([s.x?, s.y?, s.z?]))
            .collect();
        let (found, _) = time_ms("nav_find_area_all_snaps", || {
            pts.iter().map(|&pt| nav.find_area(pt)).collect::<Vec<_>>()
        });
        let found_cnt = found.iter().filter(|area| area.is_some()).count();

        let area_ids: Vec<u32> = nav.areas.iter().map(|a| a.area_id).collect();
        let n_areas = area_ids.len();
        assert!(n_areas > 0, "no areas for spatial benchmark");
        let path_pairs: Vec<_> = (0..500)
            .map(|i| {
                (
                    area_ids[(i * 37) % n_areas],
                    area_ids[(i * 113 + 17) % n_areas],
                )
            })
            .collect();
        let route = |&(a, b)| nav.find_path(a, b, PathWeight::Distance);
        let (paths, _) = time_ms("nav_find_path_500", || {
            path_pairs.iter().map(route).collect::<Vec<_>>()
        });
        let path_sum: usize = paths.iter().map(Vec::len).sum();

        let mut ra = Vec::with_capacity(100_000);
        let mut rb = Vec::with_capacity(100_000);
        // Keep this xorshift32 sequence in sync with the Blood CLI.
        let mut state = 0x5EED_1234u32;
        let mut next_ray_index = || {
            state ^= state << 13;
            state ^= state >> 17;
            state ^= state << 5;
            state as usize % n_areas
        };
        for _ in 0..100_000 {
            let a = nav.areas[next_ray_index()].centroid();
            let b = nav.areas[next_ray_index()].centroid();
            ra.push([a[0], a[1], a[2] + 64.0]);
            rb.push([b[0], b[1], b[2] + 46.0]);
        }
        let mut occ = vec![false; 100_000];
        time_ms("vis_occluded_100k", || {
            vis.occluded_into(&ra, &rb, &mut occ);
        });
        let occ_cnt = occ.iter().filter(|&&b| b).count();
        println!("control_ticks: {}", sample_ticks.len());

        let params = Params::default();
        let smoke = [Occluder {
            center: [-1000.0, -500.0, -100.0],
            radius: 144.0,
        }];
        let raycast = |obs: &[Observer]| raycast_control(&nav, &vis, obs, &smoke, &params);
        let vision = |obs: &[Observer]| vision_control(&nav, &vis, obs, &smoke, &params);
        let reach = |obs: &[Observer]| reachability_control(&nav, obs, &[], &params);
        let (rc, _) = time_ms("map_control_raycast_100t", || {
            sample_ticks
                .iter()
                .copied()
                .map(raycast)
                .collect::<Vec<_>>()
        });
        let rc_sum: f64 = rc.iter().map(|r| r.net_control as f64).sum();
        let (vc, _) = time_ms("map_control_vision_100t", || {
            sample_ticks.iter().copied().map(vision).collect::<Vec<_>>()
        });
        let vc_sum: f64 = vc.iter().map(|r| r.net_control as f64).sum();
        let (rch, _) = time_ms("map_control_reach_100t", || {
            sample_ticks.iter().copied().map(reach).collect::<Vec<_>>()
        });
        let rch_sum: f64 = rch.iter().map(|r| r.net_control as f64).sum();
        println!(
            "  spatial checks: found={}/{} path_sum={} occ={}/100000 rc={} vc={} rch={}",
            found_cnt,
            pts.len(),
            path_sum,
            occ_cnt,
            rc_sum,
            vc_sum,
            rch_sum
        );
        // Warm every Rayon worker only after the stock awpy measurements.
        // Indexed parallel iterators preserve the input order.
        println!("rayon_threads: {}", rayon::broadcast(|_| ()).len());
        let (par_found, _) = time_ms("nav_find_area_all_snaps_rayon", || {
            pts.par_iter()
                .map(|&pt| nav.find_area(pt))
                .collect::<Vec<_>>()
        });
        let (par_paths, _) = time_ms("nav_find_path_500_rayon", || {
            path_pairs.par_iter().map(route).collect::<Vec<_>>()
        });
        // A skipped write must disagree with the serial result.
        let mut par_occ: Vec<_> = occ.iter().map(|&hit| !hit).collect();
        time_ms("vis_occluded_100k_rayon", || {
            const CHUNK: usize = 256;
            (
                ra.par_chunks(CHUNK),
                rb.par_chunks(CHUNK),
                par_occ.par_chunks_mut(CHUNK),
            )
                .into_par_iter()
                .for_each(|(a, b, out)| vis.occluded_into(a, b, out));
        });
        let (par_rc, _) = time_ms("map_control_raycast_100t_rayon", || {
            sample_ticks
                .par_iter()
                .copied()
                .map(raycast)
                .collect::<Vec<_>>()
        });
        let (par_vc, _) = time_ms("map_control_vision_100t_rayon", || {
            sample_ticks
                .par_iter()
                .copied()
                .map(vision)
                .collect::<Vec<_>>()
        });
        let (par_rch, _) = time_ms("map_control_reach_100t_rayon", || {
            sample_ticks
                .par_iter()
                .copied()
                .map(reach)
                .collect::<Vec<_>>()
        });

        // Check all IDs, labels and raw float bits after the last timer.
        let serial = spatial_answers(&found, &paths, &occ, &tick_ids, [&rc, &vc, &rch]);
        let parallel = spatial_answers(
            &par_found,
            &par_paths,
            &par_occ,
            &tick_ids,
            [&par_rc, &par_vc, &par_rch],
        );
        assert!(
            serial == parallel,
            "Rayon spatial results differ from serial awpy"
        );
        if let Some(file) = args.get(5) {
            std::fs::File::create_new(file)
                .and_then(|mut output| output.write_all(&serial))
                .expect("write a new spatial check file");
        }
    } else if mode == "dump" {
        let out_dir = Path::new(args.get(5).expect("out_dir required"));
        std::fs::create_dir_all(out_dir).unwrap();
        let p = Parser::from_file(dem_path).unwrap();
        let rounds = p.rounds().unwrap();
        let players = p.players().unwrap();
        let ed = p.event_datasets().unwrap();
        let proj = p.projectiles().unwrap();
        let items = p.item_events().unwrap();
        let chat = p.chat().unwrap();
        let econ = p.round_economy().unwrap();
        let stats = p.player_stats_from(&ed, &rounds, true);
        let snaps = p
            .snapshots_query(Some(64), &HashSet::new(), 0, i32::MAX)
            .unwrap();
        fn write_json<T: serde::Serialize>(out_dir: &Path, name: &str, val: &T) {
            std::fs::write(out_dir.join(name), serde_json::to_vec(val).unwrap()).unwrap();
        }
        write_json(out_dir, "rounds.json", &rounds);
        write_json(out_dir, "players.json", &players);
        write_json(out_dir, "kills.json", &ed.kills);
        write_json(out_dir, "damages.json", &ed.damages);
        write_json(out_dir, "bomb.json", &ed.bomb);
        write_json(out_dir, "blinds.json", &ed.blinds);
        write_json(out_dir, "shots.json", &ed.shots);
        write_json(out_dir, "grenades.json", &proj.grenades);
        write_json(out_dir, "fires.json", &proj.fires);
        write_json(out_dir, "smokes.json", &proj.smokes);
        write_json(out_dir, "item_events.json", &items);
        write_json(out_dir, "chat.json", &chat);
        write_json(out_dir, "round_economy.json", &econ);
        write_json(out_dir, "player_stats.json", &stats);
        write_json(out_dir, "snapshots_64.json", &snaps);
        println!("Dumped oracle datasets to {}", out_dir.display());
    }
}
