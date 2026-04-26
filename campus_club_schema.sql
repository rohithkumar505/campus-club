-- Phase 2: Database Schema Design

-- Create Students Table
CREATE TABLE Students (
    Student_ID INT PRIMARY KEY AUTO_INCREMENT,
    FirstName VARCHAR(50) NOT NULL,
    LastName VARCHAR(50) NOT NULL,
    Email VARCHAR(100) UNIQUE NOT NULL,
    PhoneNumber VARCHAR(20),
    PasswordHash VARCHAR(255) NOT NULL,
    Department VARCHAR(100),
    GraduationYear YEAR,
    CreatedAt TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Create Clubs Table
CREATE TABLE Clubs (
    Club_ID INT PRIMARY KEY AUTO_INCREMENT,
    ClubName VARCHAR(100) UNIQUE NOT NULL,
    Description TEXT,
    Creator_ID INT NOT NULL,
    FoundationDate DATE,
    Status VARCHAR(20) DEFAULT 'Active',
    CreatedAt TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (Creator_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE,
    CHECK (Status IN ('Active', 'Inactive'))
);

-- Create Memberships Table
CREATE TABLE Memberships (
    Membership_ID INT PRIMARY KEY AUTO_INCREMENT,
    Student_ID INT NOT NULL,
    Club_ID INT NOT NULL,
    Role VARCHAR(20) DEFAULT 'Member',
    Status VARCHAR(20) DEFAULT 'Pending',
    JoiningDate DATE,
    FOREIGN KEY (Student_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE,
    FOREIGN KEY (Club_ID) REFERENCES Clubs(Club_ID) ON DELETE CASCADE,
    UNIQUE(Student_ID, Club_ID), -- A student can only have one membership record per club
    CHECK (Role IN ('Member', 'Core', 'Head')),
    CHECK (Status IN ('Pending', 'Approved', 'Rejected'))
);

-- Create Events Table
CREATE TABLE Events (
    Event_ID INT PRIMARY KEY AUTO_INCREMENT,
    Club_ID INT NOT NULL,
    EventName VARCHAR(150) NOT NULL,
    Description TEXT,
    EventDate DATE NOT NULL,
    Location VARCHAR(255),
    CreatedAt TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (Club_ID) REFERENCES Clubs(Club_ID) ON DELETE CASCADE
);

-- Create EventRegistrations Table
CREATE TABLE EventRegistrations (
    Registration_ID INT PRIMARY KEY AUTO_INCREMENT,
    Event_ID INT NOT NULL,
    Student_ID INT NOT NULL,
    Status VARCHAR(20) DEFAULT 'Registered',
    RegistrationDate TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (Event_ID) REFERENCES Events(Event_ID) ON DELETE CASCADE,
    FOREIGN KEY (Student_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE,
    UNIQUE(Event_ID, Student_ID), -- A student can only register once per event
    CHECK (Status IN ('Registered', 'Waitlisted', 'Cancelled'))
);

-- Create Attendance Table
CREATE TABLE Attendance (
    Attendance_ID INT PRIMARY KEY AUTO_INCREMENT,
    Event_ID INT NOT NULL,
    Student_ID INT NOT NULL,
    PresenceStatus VARCHAR(20) NOT NULL,
    MarkedDate TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (Event_ID) REFERENCES Events(Event_ID) ON DELETE CASCADE,
    FOREIGN KEY (Student_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE,
    UNIQUE(Event_ID, Student_ID), -- Attendance is recorded once per student per event
    CHECK (PresenceStatus IN ('Present', 'Absent'))
);

-- ==============================================
-- Sample Queries for Verification
-- ==============================================

-- 1. View all approved core members of a specific club (e.g., Club_ID = 1)
SELECT s.FirstName, s.LastName, s.Email, m.Role
FROM Students s
JOIN Memberships m ON s.Student_ID = m.Student_ID
WHERE m.Club_ID = 1 AND m.Status = 'Approved' AND m.Role IN ('Core', 'Head');

-- 2. Find pending membership requests for club heads to review
SELECT s.FirstName, s.LastName, c.ClubName, m.JoiningDate
FROM Students s
JOIN Memberships m ON s.Student_ID = m.Student_ID
JOIN Clubs c ON m.Club_ID = c.Club_ID
WHERE m.Status = 'Pending';

-- 3. Register a student for an event (Assuming Student_ID=1, Event_ID=1)
-- INSERT INTO EventRegistrations (Event_ID, Student_ID, Status) VALUES (1, 1, 'Registered');

-- 4. Mark attendance for a student at an event
-- INSERT INTO Attendance (Event_ID, Student_ID, PresenceStatus) VALUES (1, 1, 'Present')
-- ON DUPLICATE KEY UPDATE PresenceStatus = 'Present', MarkedDate = CURRENT_TIMESTAMP;

-- 5. Calculate attendance rate for a specific event
SELECT 
    e.EventName,
    COUNT(er.Student_ID) AS TotalRegistered,
    SUM(CASE WHEN a.PresenceStatus = 'Present' THEN 1 ELSE 0 END) AS TotalAttended,
    (SUM(CASE WHEN a.PresenceStatus = 'Present' THEN 1 ELSE 0 END) / NULLIF(COUNT(er.Student_ID), 0)) * 100 AS AttendanceRatePercentage
FROM Events e
LEFT JOIN EventRegistrations er ON e.Event_ID = er.Event_ID AND er.Status = 'Registered'
LEFT JOIN Attendance a ON e.Event_ID = a.Event_ID AND er.Student_ID = a.Student_ID
WHERE e.Event_ID = 1
GROUP BY e.Event_ID;
