CREATE TABLE darkrooms(
    code text PRIMARY KEY,
    location text NOT NULL,
    frame_family text NOT NULL
);
CREATE TABLE red_filters(
    serial text PRIMARY KEY,
    frame_family text NOT NULL,
    inventory_ref text NOT NULL UNIQUE
);
CREATE TABLE installed_filters(
    room text PRIMARY KEY REFERENCES darkrooms(code),
    serial text NOT NULL UNIQUE REFERENCES red_filters(serial)
);
CREATE TABLE paper_batches(
    batch text PRIMARY KEY,
    paper_class text NOT NULL CHECK(paper_class IN ('graded_fb','vc_rc'))
);
CREATE TABLE photometry_reference(
    sample_ref text PRIMARY KEY,
    paper_class text NOT NULL CHECK(paper_class IN ('graded_fb','vc_rc')),
    blue numeric(9,4) NOT NULL CHECK(blue>=0),
    green numeric(9,4) NOT NULL CHECK(green>=0),
    red numeric(9,4) NOT NULL CHECK(red>=0),
    minutes numeric(6,2) NOT NULL CHECK(minutes>0),
    measured_fog numeric(8,5) NOT NULL CHECK(measured_fog>=0)
);
