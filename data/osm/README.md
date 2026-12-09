# OpenStreetMap police station layer

`sa_police_stations.geojson` and `south_africa_boundary.geojson` are Overpass
Turbo exports made on 9 December 2026. Their embedded attribution states that
the data comes from OpenStreetMap and is made available under the Open Database
License (ODbL).

The station export contains 834 `amenity=police` point features. The build
filters these against the South Africa relation outline and excludes one point
outside the country plus 202 unnamed points inside it. The public layer keeps
the remaining 631 named features, with OSM ID, name, coordinates and feature
link. This name filter removes unmapped labels; it does not verify that every
retained feature is an operating SAPS station. The export is community mapped,
not an authoritative or guaranteed complete SAPS list.

When a published pin is opened, the build assigns the nearest named retained
station by great-circle distance. This is a geodesic Voronoi lookup from the
pin's map point. It is not an official SAPS precinct and does not imply that
police at the nearest station handled the incident. Approximate pin
coordinates remain approximate.

The map credits OpenStreetMap contributors and links the ODbL terms. Refresh
these exports from OpenStreetMap before rebuilding if the station layer needs
updating. Preserve the embedded attribution and export timestamp.
