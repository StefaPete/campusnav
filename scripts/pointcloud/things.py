"""Points for the photo view (Round 17): furniture and small things in the rooms, i.e. what the scan has in front of the walls' pictures
(surfaces.py) and over the floor's; what is a plant outdoors. Marks of the points: see tiles.py."""
import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

STEP = 200_000


def smooth(p, c, reach=0.045, times=2):
    """Measurements scatter by a centimetre or two around the real surface: every point moves onto the plane of its neighbours, colours are evened
    out where they are alike. Returns places, colours and the surfaces' directions (0, 0, 0: an edge, a leg, no surface)."""
    p, c, face = p.astype(np.float32), c.astype(np.float32), np.zeros((len(p), 3), np.float32)
    for _ in range(times):
        tree, q, r = cKDTree(p), p.copy(), c.copy()
        for a in range(0, len(p), STEP):
            d, i = tree.query(p[a:a + STEP], k=24, distance_upper_bound=reach, workers=-1)
            none = i == len(p)
            i[none] = 0
            w = np.where(none, 0, np.exp(-2 * (np.where(none, 0, d) / reach) ** 2)).astype(np.float32)
            here, near = p[a:a + STEP], p[i]
            mean = (near * w[..., None]).sum(1) / w.sum(1)[:, None]
            v = (near - mean[:, None]) * np.sqrt(w)[..., None]
            size, axes = np.linalg.eigh(np.einsum('nki,nkj->nij', v, v))
            n = axes[:, :, 0]
            plane = (size[:, 0] < 0.15 * size[:, 1]) & (size[:, 1] > 0.15 * size[:, 2]) & ((~none).sum(1) > 7)
            by = np.clip(((here - mean) * n).sum(1), -0.02, 0.02)
            q[a:a + STEP] = here - n * np.where(plane, by, 0)[:, None]
            face[a:a + STEP] = np.where(plane[:, None], n, 0)
            col = c[i]
            w = w * np.exp(-((col - c[a:a + STEP, None]) ** 2).sum(2) / (2 * 40 ** 2))
            r[a:a + STEP] = (col * w[..., None]).sum(1) / w.sum(1)[:, None]
        p, c = q, r
    return p, np.clip(c, 0, 255).astype(np.uint8), face


def pieces(p, cell):
    """Number of the piece each point belongs to (what hangs together on a grid), and how many there are."""
    i = np.floor((p - p.min(0)) / cell).astype(np.int32)
    grid = np.zeros(i.max(0) + 1, bool)
    grid[tuple(i.T)] = True
    lab, m = ndimage.label(grid, np.ones((3, 3, 3)))
    return lab[tuple(i.T)] - 1, m


def dense(p, cell=0.04, least=2.2):
    """Not the thin veils that glass, reflections and edges leave: a surface fills its cells with more points."""
    i = np.floor((p - p.min(0)) / cell).astype(np.int32)
    n = i.max(0) + 1
    at = np.ravel_multi_index(i.T, n)
    c = np.bincount(at, minlength=n.prod()).reshape(n).astype(np.float32)
    share = ndimage.uniform_filter(c, 3, mode='constant') / np.maximum(ndimage.uniform_filter((c > 0).astype(np.float32), 3, mode='constant'), 1e-6)
    return share.ravel()[at] >= least


def side(x, y):
    """Mark of an upright surface: the side it faces, 1..32 clockwise from north."""
    return 1 + np.floor(np.mod(np.arctan2(x, y), 2 * np.pi) / (2 * np.pi) * 32).astype(np.int64) % 32


def tall(p, face, eyes, high):
    """Marks for what stands as high as a wall and is not in the plan (partitions, cupboards): it is drawn only from the side it was seen from, as the
    walls are. 0: everything else, also pillars and open doors, which hide little."""
    ij = np.floor((p[:, :2] - p[:, :2].min(0)) / 0.1).astype(np.int32)
    n, bins = ij.max(0) + 1, int(high / 0.1)
    full = np.zeros((*n, bins), bool)
    full[ij[:, 0], ij[:, 1], np.clip((p[:, 2] / 0.1).astype(int), 0, bins - 1)] = True
    lab, _ = ndimage.label(ndimage.maximum_filter(full, (3, 3, 1)).mean(2) > 0.75, np.ones((3, 3)))
    long = np.array([False, *(max(s.stop - s.start for s in b) > 14 for b in ndimage.find_objects(lab))])  # over 1.2 m, a cell more on each side
    wall = long[lab]
    k = np.flatnonzero(wall[ij[:, 0], ij[:, 1]])
    up = face[k] * (np.abs(face[k][:, 2:]) < 0.4)
    _, e = cKDTree(eyes[:, :2]).query(p[k, :2], workers=-1)
    v = up[:, :2] * np.where((up[:, :2] * (eyes[e, :2] - p[k, :2])).sum(1) < 0, -1, 1)[:, None]
    # one direction for what stands together, also for edges and handles; not for the two sides of a thin partition
    at, some = np.ravel_multi_index(ij[k].T, n), (up != 0).any(1)
    total = [ndimage.uniform_filter(np.bincount(at, w, n.prod()).reshape(n), 5, mode='constant').ravel()[at] for w in (v[:, 0], v[:, 1], some.astype(float))]
    size = np.hypot(total[0], total[1])
    one = size > 0.8 * total[2]
    v = np.where(one[:, None], np.c_[total[0], total[1]], v)
    mark = np.zeros(len(p), np.uint8)
    ok = np.hypot(*v.T) > 1e-6
    mark[k[ok]] = side(*v[ok].T)
    return mark


def furniture(p, c, faces, eyes, high, least=60):
    """p: points of the rooms without walls and floor, height over the floor; faces: [(a, b)] foot of the walls, the room on the left; eyes: the
    scanner's way. Small loose pieces go, so does what hangs from the ceiling; what hangs on a wall is drawn only together with it."""
    p, c, face = smooth(p, c)
    k = dense(p)
    p, c, face = p[k], c[k], face[k]
    lab, m = pieces(p, 0.04)
    n, low = np.bincount(lab, minlength=m), ndimage.minimum(p[:, 2], lab, np.arange(m))
    mark = tall(p, face, eyes, high)
    steps = [(a + (b - a) * np.linspace(0, 1, max(2, int(np.hypot(*(b - a)) / 0.05)))[:, None], side(*np.array([a[1] - b[1], b[0] - a[0]]))) for a, b in faces]
    d, i = cKDTree(np.vstack([s for s, _ in steps])).query(p[:, :2], workers=-1)
    wall = np.concatenate([np.full(len(s), f) for s, f in steps])[i]
    hung = (low > 0.15) & (ndimage.minimum(d, lab, np.arange(m)) < 0.15) & (ndimage.mean(d, lab, np.arange(m)) < 0.45)
    keep = (n >= least) & ((low <= 0.15) | hung | (low < 1.2) & (n > 6 * least))
    k = hung[lab]
    main = np.zeros(m, np.int64)
    if k.any():
        votes = np.zeros((m, 33), np.int32)
        np.add.at(votes, (lab[k], wall[k]), 1)
        main = votes.argmax(1)
    mark[k] = main[lab[k]]
    k = keep[lab]
    return p[k], c[k], mark[k]


def plants(p, cell=0.25):
    """Which points are leaves and twigs: around them most points lie in all directions, not on surfaces (walls, cars) and not along one line (posts,
    trunks). Also: which lie on no surface (plants, posts, edges)."""
    leaf, loose, tree = np.zeros(len(p), bool), np.zeros(len(p), bool), cKDTree(p)
    for a in range(0, len(p), STEP):
        q = p[tree.query(p[a:a + STEP], k=14, workers=-1)[1]]
        q = q - q.mean(1, keepdims=True)
        w = np.linalg.eigvalsh(np.einsum('nki,nkj->nij', q, q))
        leaf[a:a + STEP], loose[a:a + STEP] = w[:, 0] > 0.06 * w[:, 2], w[:, 0] >= 0.08 * w[:, 1]
    q = (p - p.min(0)).astype(np.float64)
    i = np.floor(q / cell).astype(np.int32)
    n = i.max(0) + 1
    at = np.ravel_multi_index(i.T, n)
    cells, of = np.unique(at, return_inverse=True)
    around = lambda v: ndimage.uniform_filter(np.bincount(at, v, n.prod()).reshape(n), 3, mode='constant').ravel()[cells]
    many = around(np.ones(len(p)))
    share, mid = around(leaf.astype(float)) / many, np.stack([around(v) for v in q.T], 1) / many[:, None]
    cov = np.empty((len(cells), 3, 3))
    for j in range(3):
        for k in range(j + 1):
            cov[:, j, k] = cov[:, k, j] = around(q[:, j] * q[:, k]) / many - mid[:, j] * mid[:, k]
    w = np.linalg.eigvalsh(cov)
    line = (w[:, 2] > 12 * w[:, 1]) & (w[:, 1] < 0.12 ** 2)
    return (leaf & (share > 0.5)[of] | (share > 0.8)[of]) & ~line[of], loose
