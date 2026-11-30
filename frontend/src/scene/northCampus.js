// Interpretive massing of Chyutin Architects' 2013 North Campus competition plan.
// The Forum runs from the Ramot entrance through the academic courts toward Marcus.
// https://chyutin.com/content/bgu-academic-forum
// https://www.da-magazine.co.il/wp-content/uploads/2015/02/04.jpg
// Local metres: u runs across the Forum, v runs along it toward Ramot.
const angle = 25 * Math.PI / 180;
const c = Math.cos(angle), s = Math.sin(angle);
function xy([u, v]) {
  return [1045 + u * c + v * s, 1070 - u * s + v * c];
}

function contains(polygon, x, y) {
  let inside = false;
  for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i++) {
    const [ax, ay] = polygon[i], [bx, by] = polygon[j];
    if ((ay > y) !== (by > y) && x < (bx - ax) * (y - ay) / (by - ay) + ax) inside = !inside;
  }
  return inside;
}

// Open courts face a shared walk. Each polygon is an actual footprint in the
// proposal, leaving the interior of its court unbuilt in both 2D and 3D.
const wings = [
  ['Southern research court', 5, [[26,7],[101,7],[101,62],[86,62],[86,23],[42,23],[42,52],[26,52]]],
  ['Conference centre', 3, [[128,3],[190,3],[202,23],[180,42],[128,30]]],
  ['Applied sciences', 6, [[25,78],[106,78],[106,139],[91,139],[91,95],[42,95],[42,123],[25,123]]],
  ['Engineering laboratories', 5, [[127,66],[213,66],[213,118],[196,118],[196,83],[143,83],[143,111],[127,111]]],
  ['Northern research court', 5, [[26,164],[108,164],[108,224],[90,224],[90,181],[42,181],[42,212],[26,212]]],
  ['Teaching laboratories', 6, [[134,151],[220,151],[220,214],[203,214],[203,168],[150,168],[150,196],[134,196]]],
  ['South teaching wing', 5, [[-68,55],[-13,55],[-13,79],[-27,79],[-27,71],[-68,71]]],
  ['Central teaching wing', 5, [[-114,125],[-13,125],[-13,152],[-30,152],[-30,141],[-114,141]]],
  ['Forum classrooms', 5, [[-147,204],[-13,204],[-13,230],[-33,230],[-33,220],[-147,220]]],
  ['Ramot faculty residences', 4, [[-166,321],[-70,321],[-70,339],[-149,339],[-149,349],[-166,349]]],
  ['Entrance square residences', 4, [[-81,277],[-21,277],[-21,308],[-38,308],[-38,293],[-81,293]]],
];
const walks = [
  [15, [[0,358],[0,28],[-10,5]]],
  [6, [[-10,5],[-40,26],[-72,31]]],
  [5, [[-10,5],[52,-10],[111,-20],[157,-36]]],
  [5, [[-105,96],[0,96],[13,96],[13,66],[119,66],[119,40]]],
  [5, [[-148,173],[0,173],[14,173],[14,150],[120,150],[120,127],[219,127]]],
  [5, [[-193,289],[-99,256],[0,256],[120,250],[222,250]]],
  [4, [[-72,31],[-87,70],[-123,111],[-157,153],[-185,183]]],
  [4, [[-185,183],[-230,189],[-268,216],[-239,277],[-193,289]]],
  [4, [[120,40],[120,250]]],
];
const squares = [
  [[-24,316],[24,316],[24,350],[-24,350]],
  [[-18,15],[15,2],[27,2],[27,46],[-18,46]],
];

export function northCampusDesign(sc, categories) {
  const site = sc.interventions?.find(i => i.id === 'int_infill_Z1_bgu_north_quarter');
  if (!site) return null;
  const buildings = wings.map(([name, floors, shape], i) => {
    const footprint = shape.map(xy);
    const center = footprint.reduce(([x,y], p) => [x+p[0]/footprint.length, y+p[1]/footprint.length], [0,0]);
    const category = categories.indexOf(name.includes('residences') ? 'dormitory' : 'bgu_academic');
    return ['north_plan_' + i, name, category, 'north_campus_plan', footprint, ...center, floors*3.7, 1, floors, 0, 0];
  });
  const trees = [];
  const addTree = (u, v, radius) => {
    const [x,y] = xy([u,v]);
    if (contains(site.geometry,x,y)) trees.push([x,y,radius,radius*1.85,0]);
  };
  for (let v=27; v<344; v+=12) {
    if ([66,96,150,173,256].some(junction => Math.abs(v-junction)<6)) continue;
    addTree(-8.5,v,3.4); addTree(8.5,v,3.4);
  }
  // Plant the rail-side park around the existing building and between classroom wings.
  for (let v=72; v<=310; v+=17) {
    for (let u=-300; u<-40; u+=19) {
      const a=u+5*Math.sin(v+u), b=v+5*Math.cos(u-v);
      if ((a > -254 && a < -157 && b > 171 && b < 270) || wings.some(w => contains(w[2],a,b))) continue;
      addTree(a,b,3.6+1.2*Math.sin(a));
    }
  }
  return {
    inside: (x,y) => contains(site.geometry,x,y),
    buildings, trees, paths: walks.map(([width, points]) => ({width, points:points.map(xy)})),
    plazas: squares.map(p => p.map(xy)),
    forum: xy([0,175]),
  };
}
