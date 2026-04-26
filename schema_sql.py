# Single source of truth for SQLite DDL (no seed data; app uses live data only).
SCHEMA = """
CREATE TABLE IF NOT EXISTS Students (
    Student_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    FirstName VARCHAR(50) NOT NULL,
    LastName VARCHAR(50) NOT NULL,
    Email VARCHAR(100) UNIQUE NOT NULL,
    PhoneNumber VARCHAR(20),
    PasswordHash VARCHAR(255) NOT NULL,
    Department VARCHAR(100),
    GraduationYear INTEGER,
    Bio TEXT,
    CreatedAt TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS Clubs (
    Club_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    ClubName VARCHAR(100) UNIQUE NOT NULL,
    Description TEXT,
    Creator_ID INTEGER NOT NULL,
    FoundationDate DATE,
    Status VARCHAR(20) DEFAULT 'Active',
    Announcement TEXT,
    CreatedAt TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (Creator_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE,
    CHECK (Status IN ('Active', 'Inactive'))
);

CREATE TABLE IF NOT EXISTS Memberships (
    Membership_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    Student_ID INTEGER NOT NULL,
    Club_ID INTEGER NOT NULL,
    Role VARCHAR(20) DEFAULT 'Member',
    Status VARCHAR(20) DEFAULT 'Pending',
    JoiningDate DATE,
    FOREIGN KEY (Student_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE,
    FOREIGN KEY (Club_ID) REFERENCES Clubs(Club_ID) ON DELETE CASCADE,
    UNIQUE(Student_ID, Club_ID),
    CHECK (Role IN ('Member', 'Core', 'Head')),
    CHECK (Status IN ('Pending', 'Approved', 'Rejected'))
);

CREATE TABLE IF NOT EXISTS Events (
    Event_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    Club_ID INTEGER NOT NULL,
    EventName VARCHAR(150) NOT NULL,
    Description TEXT,
    EventDate DATE NOT NULL,
    Location VARCHAR(255),
    MaxCapacity INTEGER,
    RepeatNote TEXT,
    PosterFileName TEXT,
    CreatedAt TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (Club_ID) REFERENCES Clubs(Club_ID) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS EventRegistrations (
    Registration_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    Event_ID INTEGER NOT NULL,
    Student_ID INTEGER NOT NULL,
    Status VARCHAR(20) DEFAULT 'Registered',
    RegistrationDate TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (Event_ID) REFERENCES Events(Event_ID) ON DELETE CASCADE,
    FOREIGN KEY (Student_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE,
    UNIQUE(Event_ID, Student_ID),
    CHECK (Status IN ('Registered', 'Waitlisted', 'Cancelled'))
);

CREATE TABLE IF NOT EXISTS Attendance (
    Attendance_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    Event_ID INTEGER NOT NULL,
    Student_ID INTEGER NOT NULL,
    PresenceStatus VARCHAR(20) NOT NULL,
    MarkedDate TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (Event_ID) REFERENCES Events(Event_ID) ON DELETE CASCADE,
    FOREIGN KEY (Student_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE,
    UNIQUE(Event_ID, Student_ID),
    CHECK (PresenceStatus IN ('Present', 'Absent'))
);

CREATE TABLE IF NOT EXISTS Notifications (
    Notification_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    Student_ID INTEGER NOT NULL,
    Message TEXT NOT NULL,
    Category VARCHAR(40) DEFAULT 'info',
    IsRead INTEGER NOT NULL DEFAULT 0,
    CreatedAt TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (Student_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE,
    CHECK (IsRead IN (0, 1))
);

CREATE TABLE IF NOT EXISTS EventComments (
    Comment_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    Event_ID INTEGER NOT NULL,
    Student_ID INTEGER NOT NULL,
    Body TEXT NOT NULL,
    CreatedAt TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (Event_ID) REFERENCES Events(Event_ID) ON DELETE CASCADE,
    FOREIGN KEY (Student_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS AuditLog (
    Audit_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    Actor_ID INTEGER NOT NULL,
    Action VARCHAR(80) NOT NULL,
    Entity VARCHAR(50) NOT NULL,
    Entity_ID INTEGER,
    Detail TEXT,
    CreatedAt TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (Actor_ID) REFERENCES Students(Student_ID) ON DELETE CASCADE
);
"""
